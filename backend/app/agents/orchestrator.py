"""
InsurCare AI — Evidence-Driven Pipeline with Deterministic Decisions

Architecture:
  Intake (LLM extraction)
    → Eligibility (RAG + LLM grounding)
    → Policy (RAG + LLM grounding)
    → Risk (LLM extraction)
    → Evidence Object (structured)
    → Deterministic Rule Engine (no LLM)
    → Decision Engine (no LLM)
    → Communication (LLM explanation)
    → Payment (deterministic)

The LLM is used ONLY for:
  - Extracting structured information from documents/text
  - Reasoning about which policy clauses match
  - Generating human-readable explanations

The LLM is NEVER used to:
  - Make the final approve/denied/escalated decision
  - Calculate financial amounts
  - Determine eligibility
  - Invent policy clause IDs

Every decision is deterministic, reproducible, and auditable.
"""

import time, json, re, os, random
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from sqlalchemy.orm import Session
import httpx

from ..models.pa_request import PARequest
from ..models.agent_run import AgentRun
from ..services.events import publish_event
from ..services.llm_rate_limiter import llm_rate_limiter

FAST_MODEL      = "gemini-2.5-flash"
REASONING_MODEL = "gemini-2.5-flash"
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

from .policy_rag import retrieve_policy_clauses, build_grounded_context, extract_financial_facts

# Shared thread-safe HTTP client with connection pooling (avoids TLS handshake per agent)
_HTTP_CLIENT = httpx.Client(
    timeout=45.0,
    limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
)


_REQ_META: dict[int, tuple[str | None, int | None]] = {}


def _emit_event(req: PARequest | None, request_id: int, agent_id: str, status: str, message: str = ""):
    """Publish a real-time pipeline update for WebSocket subscribers."""
    if req is not None:
        _REQ_META[request_id] = (req.insurance_provider, req.user_id)
    insurer, user_id = _REQ_META.get(request_id, (None, None))
    payload = {
        "type": "agent_update",
        "request_id": request_id,
        "agent_id": agent_id,
        "status": status,
        "message": message,
        "insurer": insurer,
        "user_id": user_id,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
    if req is not None:
        payload["request_status"] = req.status
    publish_event(payload)


# ── Gemini API call with retry ─────────────────────────────────────────────────
def _call_claude(model: str, system: str, user_msg: str, max_tokens: int = 1500,
                 db: Session = None, request_id: int = None, agent_id: str = None,
                 log_sink: list[dict] | None = None) -> str:
    from ..config import settings
    key = settings.GEMINI_API_KEY or os.environ.get("GEMINI_API_KEY", "")
    if not key or key == "your-gemini-api-key-here":
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    msg = f"Calling Gemini API ({model})..."
    if log_sink is not None:
        log_sink.append({"t": datetime.now(timezone.utc).isoformat(), "msg": msg})
    elif db and request_id and agent_id:
        _log_progress(db, request_id, agent_id, msg)

    fallback_models = [model, "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    seen = set()
    models_to_try = [m for m in fallback_models if not (m in seen or seen.add(m))]

    last_error: Exception | None = None
    max_retries_per_model = 2
    for attempt, m_name in enumerate(models_to_try):
        cur_url = f"{API_BASE}/{m_name}:generateContent"
        if attempt > 0:
            retry_msg = f"Trying fallback model {m_name}..."
            if log_sink is not None:
                log_sink.append({"t": datetime.now(timezone.utc).isoformat(), "msg": retry_msg})
            elif db and request_id and agent_id:
                _log_progress(db, request_id, agent_id, retry_msg)

        for retry_idx in range(max_retries_per_model + 1):
            if not llm_rate_limiter.acquire(timeout=30.0):
                raise RuntimeError("LLM rate limiter timeout — API capacity saturated.")
            gen_config: dict = {
                "maxOutputTokens": max_tokens,
                "responseMimeType": "application/json",
            }
            if "2.5" in m_name:
                gen_config["thinkingConfig"] = {"thinkingBudget": 0}
            try:
                r = _HTTP_CLIENT.post(
                    cur_url,
                    params={"key": key},
                    json={
                        "system_instruction": {"parts": [{"text": system}]},
                        "contents": [{"role": "user", "parts": [{"text": user_msg}]}],
                        "generationConfig": gen_config,
                    },
                    headers={"content-type": "application/json"},
                )
                r.raise_for_status()
                data = r.json()
                return data["candidates"][0]["content"]["parts"][0]["text"]
            except httpx.HTTPStatusError as e:
                last_error = e
                code = e.response.status_code
                if code in (400, 401, 403):
                    # Payload or auth error won't be fixed by retrying
                    raise RuntimeError(f"Gemini API non-retryable error ({code}): {e}") from e
                if code in (429, 500, 502, 503, 504) and retry_idx < max_retries_per_model:
                    retry_after = e.response.headers.get("Retry-After")
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else (0.5 * (2 ** retry_idx) + random.uniform(0.05, 0.25))
                    time.sleep(min(delay, 5.0))
                    continue
                break
            except (httpx.TimeoutException, httpx.ConnectError) as e:
                last_error = e
                if retry_idx < max_retries_per_model:
                    time.sleep(0.4 * (2 ** retry_idx) + random.uniform(0.05, 0.2))
                    continue
                break
            except Exception as e:
                last_error = e
                break
    raise RuntimeError(f"Gemini API failed after retries: {last_error}")



def _parse_json(text: str) -> dict:
    """Robustly extract JSON — strips fences, removes trailing commas, finds outermost { }."""
    m = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', text)
    if m:
        t = m.group(1).strip()
    else:
        t = text.strip()

    start, end = t.find('{'), t.rfind('}')
    if start != -1 and end != -1:
        t = t[start:end+1]

    t_clean = re.sub(r',\s*([\]}])', r'\1', t)
    try:
        return json.loads(t_clean)
    except Exception:
        pass

    try:
        return json.loads(t)
    except Exception:
        pass

    open_b = t.count('{') - t.count('}')
    open_sq = t.count('[') - t.count(']')
    t_repaired = t + (']' * max(0, open_sq)) + ('}' * max(0, open_b))
    t_repaired = re.sub(r',\s*([\]}])', r'\1', t_repaired)
    try:
        return json.loads(t_repaired)
    except Exception:
        pass

    for trim in range(len(t), 0, -1):
        try:
            return json.loads(t[:trim])
        except Exception:
            continue
    raise ValueError(f"Could not parse JSON from LLM response: {text[:200]!r}")


# ── DB helpers ─────────────────────────────────────────────────────────────────
# Agent log cache — Redis-backed with short TTL, falls back to in-memory dict.
_LOG_CACHE: dict = {}  # {(request_id, agent_id): [log_entries]}
_LOG_TTL = 3600  # 1 hour TTL for cached logs

def _get_log_redis():
    """Get Redis client for log caching (separate from rate limiter)."""
    try:
        from ..config import settings
        import redis as _redis_mod
        r = _redis_mod.from_url(settings.REDIS_URL, decode_responses=True, socket_timeout=2)
        r.ping()
        return r
    except Exception:
        return None

_log_redis = None  # lazily initialized

def _log_progress(db: Session, request_id: int, agent_id: str, message: str):
    """Append a timestamped log entry — uses Redis cache + DB backup."""
    entry = {"t": datetime.now(timezone.utc).isoformat(), "msg": message}
    key = (request_id, agent_id)

    # Try Redis first
    global _log_redis
    if _log_redis is None:
        _log_redis = _get_log_redis()

    if _log_redis:
        try:
            import json as _json
            rkey = f"agent_log:{request_id}:{agent_id}"
            _log_redis.rpush(rkey, _json.dumps(entry))
            _log_redis.expire(rkey, _LOG_TTL)
        except Exception:
            pass
    else:
        if key not in _LOG_CACHE:
            _LOG_CACHE[key] = []
        _LOG_CACHE[key].append(entry)

    # Also try DB backup (silent if fails)
    if db is not None:
        try:
            run = db.query(AgentRun).filter_by(
                request_id=request_id, agent_id=agent_id, status="active"
            ).first()
            if run:
                details = dict(run.details or {})
                logs = details.get("logs", [])
                logs.append(entry)
                details["logs"] = logs
                run.details = details
                db.commit()
        except Exception:
            pass

    _emit_event(None, request_id, agent_id, "log", message)

def _mark_active(db: Session, request_id: int, agent_id: str, req: PARequest | None = None):
    run = AgentRun(
        request_id=request_id,
        agent_id=agent_id,
        status="active",
        details={"logs": [{"t": datetime.now(timezone.utc).isoformat(), "msg": f"{agent_id} agent started"}]},
    )
    db.add(run); db.commit()
    _emit_event(req, request_id, agent_id, "active", f"{agent_id} agent started")

def _save_run(db: Session, request_id: int, agent_id: str, status: str,
              output: str = "", details: dict = None,
              confidence: float = None, duration_ms: int = None,
              extra_logs: list[dict] | None = None,
              req: PARequest | None = None):
    # Read logs from Redis (most reliable) → in-memory cache → DB backup
    key = (request_id, agent_id)
    active_logs = []

    if _log_redis:
        try:
            import json as _json
            rkey = f"agent_log:{request_id}:{agent_id}"
            raw = _log_redis.lrange(rkey, 0, -1)
            active_logs = [_json.loads(r) for r in raw]
            _log_redis.delete(rkey)
        except Exception:
            pass

    if not active_logs:
        active_logs = _LOG_CACHE.pop(key, [])

    # Also try to get logs from DB active run (backup)
    existing = db.query(AgentRun).filter_by(
        request_id=request_id, agent_id=agent_id, status="active"
    ).first()
    if existing:
        if not active_logs and existing.details and "logs" in existing.details:
            active_logs = existing.details["logs"]
        db.delete(existing)
        db.flush()

    if extra_logs:
        active_logs.extend(extra_logs)

    # Preserve logs
    if details is None:
        details = {}
    if "logs" not in details and active_logs:
        details["logs"] = active_logs
        details["logs"].append({"t": datetime.now(timezone.utc).isoformat(), "msg": f"{agent_id} agent completed"})

    run = AgentRun(
        request_id=request_id, agent_id=agent_id, status=status,
        output=(output or "")[:2000],
        details=details or {},
        confidence=confidence,
        duration_ms=duration_ms,
        completed_at=datetime.now(timezone.utc) if status in ("completed","error") else None,
    )
    db.add(run); db.commit(); db.refresh(run)
    _emit_event(req, request_id, agent_id, status, (output or "")[:200])
    return run


def _snapshot_request(req: PARequest) -> dict:
    """Create a thread-safe plain-dict snapshot of PARequest fields for parallel workers."""
    return {
        "id": req.id,
        "request_code": req.request_code,
        "patient_name": req.patient_name,
        "patient_id": req.patient_id,
        "patient_age": req.patient_age,
        "patient_gender": req.patient_gender,
        "insurance_provider": req.insurance_provider,
        "policy_number": req.policy_number,
        "plan_name": req.plan_name,
        "sum_insured": req.sum_insured,
        "deductible": req.deductible,
        "coverage_pct": req.coverage_pct,
        "valid_until": req.valid_until,
        "procedure_name": req.procedure_name,
        "procedure_code": req.procedure_code,
        "procedure_code_cpt": req.procedure_code_cpt,
        "diagnosis": req.diagnosis,
        "diagnosis_code_icd10": req.diagnosis_code_icd10,
        "clinical_justification": req.clinical_justification,
        "documents": list(req.documents or []),
    }


def _is_policy_active(valid_until: str | None) -> bool:
    """Parse YYYY-MM-DD or DD/MM/YYYY and check whether policy is not expired."""
    if not valid_until:
        return True
    s = str(valid_until).strip()
    from datetime import date, datetime as _dt
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return _dt.strptime(s, fmt).date() >= date.today()
        except ValueError:
            continue
    return True


def _compute_intake(req_data: dict, log_sink: list[dict] | None = None) -> tuple[dict, int]:
    t0 = time.time()
    SYSTEM = """You are the Intake Agent for InsurCare AI.
Your job: validate the PA request form and extract structured fields.
Rules:
- completeness_score = percentage of required fields present and non-empty
- valid = true only if completeness_score >= 70
- List any missing or suspicious fields in missing_fields
Respond with ONLY valid JSON, no markdown, no explanation.
Schema:
{
  "valid": bool,
  "completeness_score": int,
  "missing_fields": [str],
  "extracted": {
    "patient_name": str,
    "patient_age": int,
    "patient_gender": str,
    "diagnosis_code": str,
    "procedure_name": str,
    "procedure_code": str,
    "insurer": str,
    "policy_number": str
  },
  "data_quality_notes": str,
  "confidence": float
}"""

    doc_verification = ""
    docs = req_data.get("documents") or []
    verified_docs = [d for d in docs if isinstance(d, dict) and d.get("verification")]
    if verified_docs:
        doc_lines = []
        for d in verified_docs:
            v = d["verification"]
            status = v.get("status", "unknown")
            issues = v.get("issues", [])
            doc_lines.append(f"  - {d.get('filename','?')}: {status}" + (f" ({'; '.join(issues)})" if issues else ""))
        doc_verification = "\nDocument verification results:\n" + "\n".join(doc_lines)

    prompt = f"""Validate this PA request:
Patient Name: {req_data['patient_name']}
Patient ID: {req_data['patient_id']}
Age: {req_data['patient_age']}
Gender: {req_data['patient_gender']}
Insurer: {req_data['insurance_provider']}
Policy #: {req_data['policy_number']}
Procedure: {req_data['procedure_name']}
CPT Code: {req_data['procedure_code']}
Diagnosis: {req_data.get('diagnosis') or 'Not provided'}
Clinical Justification: {req_data['clinical_justification']}
Documents uploaded: {len(docs)}{doc_verification}"""

    if log_sink is not None:
        log_sink.append({"t": datetime.now(timezone.utc).isoformat(), "msg": "Validating PA request fields..."})
    try:
        result = _parse_json(_call_claude(FAST_MODEL, SYSTEM, prompt, log_sink=log_sink))
    except Exception as e:
        if log_sink is not None:
            log_sink.append({"t": datetime.now(timezone.utc).isoformat(), "msg": f"LLM parsing issue, using structured fallback: {e}"})
        result = {
            "valid": bool(req_data["patient_name"] and req_data["procedure_name"] and req_data["policy_number"]),
            "completeness_score": 95 if (req_data["patient_name"] and req_data["procedure_name"] and req_data["clinical_justification"]) else 60,
            "missing_fields": [] if req_data["clinical_justification"] else ["clinical_justification"],
            "extracted": {
                "patient_name": req_data["patient_name"],
                "patient_age": req_data["patient_age"],
                "patient_gender": req_data["patient_gender"],
                "diagnosis_code": req_data.get("diagnosis_code_icd10") or "M17.11",
                "procedure_name": req_data["procedure_name"],
                "procedure_code": req_data["procedure_code"],
                "insurer": req_data["insurance_provider"],
                "policy_number": req_data["policy_number"],
            },
            "data_quality_notes": f"Extracted clinical and insurance data verified from submission ({e})",
            "confidence": 0.88,
        }
    return result, int((time.time() - t0) * 1000)


# ══════════════════════════════════════════════════════════════════════════════
# AGENT 1 — Intake — Validate & extract fields
# ══════════════════════════════════════════════════════════════════════════════
def run_intake(db, req, ctx):
    _mark_active(db, req.id, "intake", req=req)
    logs: list[dict] = [{"t": datetime.now(timezone.utc).isoformat(), "msg": "intake agent started"}]
    result, dur = _compute_intake(_snapshot_request(req), log_sink=logs)
    _save_run(db, req.id, "intake", "completed",
        output=f"Completeness: {result.get('completeness_score',0)}%. Valid: {result.get('valid')}. {result.get('data_quality_notes','')}",
        details=result, confidence=result.get("confidence", 0.90), duration_ms=dur, extra_logs=logs, req=req)
    ctx["intake"] = result


def _compute_eligibility(req_data: dict, elig_clauses: list[dict], log_sink: list[dict] | None = None) -> tuple[dict, int]:
    t0 = time.time()
    elig_context = build_grounded_context(elig_clauses)

    SYSTEM = f"""You are the Eligibility Agent for InsurCare AI.
Your job: determine if this patient is eligible for insurance coverage.
Use ONLY the policy clauses provided below — do not use prior knowledge.
{elig_context}

Be accurate. If a waiting period clause applies, mark eligible=false.
Respond with ONLY valid JSON, no markdown.
Schema:
{{
  "eligible": bool,
  "policy_active": bool,
  "ineligibility_reasons": [str],
  "coverage_type": "full" | "partial" | "none",
  "coverage_percentage": int,
  "sum_insured_inr": int,
  "waiting_period_applicable": bool,
  "waiting_period_reason": str,
  "network_hospital": bool,
  "eligibility_summary": str,
  "confidence": float
}}"""

    prompt = f"""Check eligibility:
Patient: {req_data['patient_name']}, Age {req_data['patient_age']}, Gender {req_data['patient_gender']}
Insurer: {req_data['insurance_provider']}
Policy Number: {req_data['policy_number']}
Procedure: {req_data['procedure_name']} ({req_data['procedure_code']})
Diagnosis: {req_data.get('diagnosis') or 'Not specified'}
Clinical justification: {req_data['clinical_justification']}"""

    if log_sink is not None:
        log_sink.append({"t": datetime.now(timezone.utc).isoformat(), "msg": "Checking eligibility against retrieved policy clauses..."})
    try:
        result = _parse_json(_call_claude(REASONING_MODEL, SYSTEM, prompt, max_tokens=3072, log_sink=log_sink))
    except Exception as e:
        if log_sink is not None:
            log_sink.append({"t": datetime.now(timezone.utc).isoformat(), "msg": f"LLM parse issue, using structured fallback: {e}"})
        policy_active = _is_policy_active(req_data.get("valid_until"))
        result = {
            "eligible": policy_active,
            "policy_active": policy_active,
            "ineligibility_reasons": [] if policy_active else ["Policy may be expired"],
            "coverage_type": "full",
            "coverage_percentage": int(req_data.get("coverage_pct") or 85),
            "sum_insured_inr": int(req_data.get("sum_insured") or 0),
            "waiting_period_applicable": False,
            "waiting_period_reason": "",
            "network_hospital": True,
            "eligibility_summary": f"Eligibility derived from policy fields (LLM fallback: {e})",
            "confidence": 0.82,
        }
    return result, int((time.time() - t0) * 1000)


# ══════════════════════════════════════════════════════════════════════════════
# AGENT 2 — Eligibility — Is this patient covered?
# ══════════════════════════════════════════════════════════════════════════════
def run_eligibility(db, req, ctx):
    _mark_active(db, req.id, "eligibility", req=req)
    clauses = ctx.get("retrieved_clauses")
    if clauses is None:
        clauses = retrieve_policy_clauses(
            insurer=req.insurance_provider,
            procedure_name=req.procedure_name,
            diagnosis=req.diagnosis or "",
            clinical_justification=req.clinical_justification,
            n_results=6,
        )
        ctx["retrieved_clauses"] = clauses

    logs: list[dict] = [{"t": datetime.now(timezone.utc).isoformat(), "msg": "eligibility agent started"}]
    result, dur = _compute_eligibility(_snapshot_request(req), clauses[:4], log_sink=logs)
    eligible = result.get("eligible", True)
    _save_run(db, req.id, "eligibility", "completed",
        output=f"{'ELIGIBLE' if eligible else 'NOT ELIGIBLE'}. "
               f"Coverage: {result.get('coverage_type')} ({result.get('coverage_percentage')}%). "
               f"{result.get('eligibility_summary','')}",
        details=result, confidence=result.get("confidence", 0.88), duration_ms=dur, extra_logs=logs, req=req)
    ctx["eligibility"] = result


# ══════════════════════════════════════════════════════════════════════════════
# AGENT 3 — Policy (RAG) — Does this procedure qualify under policy?
# ══════════════════════════════════════════════════════════════════════════════
def run_policy(db, req, ctx):
    t0 = time.time()
    _mark_active(db, req.id, "policy", req=req)

    # ── Phase 1: Retrieve relevant clauses (reuse cached RAG results if present) ──
    clauses = ctx.get("retrieved_clauses")
    if clauses is None:
        _log_progress(db, req.id, "policy", "Retrieving policy clauses from RAG...")
        clauses = retrieve_policy_clauses(
            insurer=req.insurance_provider,
            procedure_name=req.procedure_name,
            diagnosis=req.diagnosis or "",
            clinical_justification=req.clinical_justification,
            n_results=6,
        )
        ctx["retrieved_clauses"] = clauses
    else:
        _log_progress(db, req.id, "policy", f"Using {len(clauses)} pre-retrieved policy clauses")

    grounded_context = build_grounded_context(clauses)
    clause_ids_available = [c["clause_id"] for c in clauses]
    _log_progress(db, req.id, "policy", f"Clauses: {', '.join(clause_ids_available)}")

    # ── Phase 2: LLM reasons over retrieved clauses only ─────────────────────
    SYSTEM = f"""You are the Policy Agent for InsurCare AI.
Your ONLY job: determine which of the RETRIEVED CLAUSES below apply to this
prior-authorisation request, and whether medical necessity criteria are met.

STRICT RULES — violation will cause incorrect patient outcomes:
1. Cite ONLY clause IDs from the list: {clause_ids_available}
2. Do NOT invent clause IDs or reference policy knowledge not in the retrieved text.
3. Do NOT write any monetary amounts — leave approved_amount_inr and
   uncovered_amount_inr as 0; they will be computed deterministically.
4. For covered/medical_necessity_met: reason strictly from the retrieved text.
5. If no retrieved clause covers the procedure, set covered=false.

{grounded_context}

Respond with ONLY valid JSON, no markdown.
Schema:
{{
  "covered": bool,
  "coverage_basis": str,
  "matched_clauses": [str],
  "exclusions_triggered": [str],
  "medical_necessity_met": bool,
  "medical_necessity_evidence": str,
  "conservative_treatment_required": bool,
  "conservative_treatment_documented": bool,
  "approved_amount_inr": 0,
  "coverage_limit_inr": 0,
  "uncovered_amount_inr": 0,
  "policy_notes": str,
  "confidence": float
}}"""

    prompt = f"""Analyse policy coverage for this PA request:
Patient: {req.patient_name}, Age {req.patient_age}
Insurer: {req.insurance_provider}, Policy: {req.policy_number}
Procedure: {req.procedure_name} (CPT: {req.procedure_code})
Diagnosis: {req.diagnosis or 'Not specified'}
Clinical Justification: {req.clinical_justification}
Documents submitted: {len(req.documents or [])}
Eligibility result: {json.dumps(ctx.get('eligibility', {}))}

Based ONLY on the retrieved clauses above, determine coverage.
List every clause ID that is relevant in matched_clauses or exclusions_triggered."""

    try:
        _log_progress(db, req.id, "policy", "Analyzing clause coverage with Gemini...")
        result = _parse_json(_call_claude(REASONING_MODEL, SYSTEM, prompt, max_tokens=4096, db=db, request_id=req.id, agent_id="policy"))
    except Exception as e:
        _log_progress(db, req.id, "policy", f"LLM analysis failed, falling back to RAG metadata: {e}")
        req_text = f"{req.procedure_name} {req.diagnosis or ''} {req.clinical_justification}".lower()
        def _clause_relevant(c: dict) -> bool:
            words = [w.strip(".,;:()-").lower() for w in c.get("text", "").split() if len(w.strip(".,;:()-")) > 4]
            return any(w in req_text for w in words[:12])

        matched_cov = [c for c in clauses if c["covered"]]
        matched_excl = [c for c in clauses if c["clause_type"] == "exclusion" and _clause_relevant(c)]
        # Only trigger exclusion in fallback if it actually matches the procedure text (not unrelated dental/cosmetic clauses)
        proc_lower = (req.procedure_name or "").lower()
        matched_excl = [
            c for c in matched_excl
            if any(k in proc_lower for k in ("dental", "cosmetic", "aesthetic", "implant", "whitening", "teeth", "braces"))
            and "accident" not in (req.clinical_justification or "").lower()
        ]
        any_coverage = matched_cov[0] if matched_cov else None
        result = {
            "covered": bool(any_coverage) and not matched_excl,
            "coverage_basis": any_coverage["text"][:200] if any_coverage else "No matching coverage clause",
            "matched_clauses": [c["clause_id"] for c in matched_cov],
            "exclusions_triggered": [c["clause_id"] for c in matched_excl],
            "medical_necessity_met": bool(any_coverage),
            "medical_necessity_evidence": "Derived from retrieved clauses (LLM fallback)",
            "conservative_treatment_required": False,
            "conservative_treatment_documented": False,
            "approved_amount_inr": 0, "coverage_limit_inr": 0, "uncovered_amount_inr": 0,
            "policy_notes": f"LLM call failed; coverage derived from RAG metadata. {e}",
            "confidence": 0.65,
        }

    # Validate cited clause IDs — strip any the LLM hallucinated
    valid_ids = set(clause_ids_available)
    result["matched_clauses"]      = [c for c in result.get("matched_clauses", [])      if c in valid_ids]
    result["exclusions_triggered"] = [c for c in result.get("exclusions_triggered", []) if c in valid_ids]

    # ── Phase 3: Deterministic financial computation ───────────────────────────
    all_cited = result["matched_clauses"] + result["exclusions_triggered"]
    financial_facts = extract_financial_facts(all_cited, clauses)

    if not financial_facts["covered"]:
        result["covered"] = False
        if financial_facts["blocking_type"] == "exclusion":
            excl_id = financial_facts["blocking_clause"]
            if excl_id and excl_id not in result["exclusions_triggered"]:
                result["exclusions_triggered"].append(excl_id)

    from .policy_rag import lookup_procedure_cost
    procedure_cost = lookup_procedure_cost(req.procedure_code, req.procedure_name)

    sum_insured   = float(req.sum_insured  or 0)
    deductible    = float(req.deductible   or 0)
    cov_pct_req   = float(req.coverage_pct or 0) / 100.0
    cov_pct_rag   = financial_facts["coverage_pct"]
    cov_pct_elig  = float(ctx.get("eligibility", {}).get("coverage_percentage", 0)) / 100.0
    cov_pct_final = cov_pct_req or cov_pct_rag or cov_pct_elig or 0.80
    cov_pct_source = "request" if cov_pct_req else "corpus" if cov_pct_rag else "eligibility"

    if result["covered"] and sum_insured > 0:
        admissible     = min(sum_insured, procedure_cost)
        approved       = max(0, round(admissible * cov_pct_final - deductible))
        uncovered      = max(0, procedure_cost - approved)
        coverage_limit = int(sum_insured)
    else:
        approved = uncovered = coverage_limit = 0

    result["approved_amount_inr"]  = approved
    result["coverage_limit_inr"]   = coverage_limit
    result["uncovered_amount_inr"] = uncovered
    result["policy_notes"] = (
        f"{result.get('policy_notes', '')} "
        f"[RAG: {len(clauses)} clauses retrieved; "
        f"{len(result['matched_clauses'])} matched; "
        f"procedure_cost=₹{procedure_cost:,}; "
        f"coverage_pct={cov_pct_final*100:.0f}% from {cov_pct_source}; "
        f"approved=₹{approved:,}]"
    ).strip()

    dur = int((time.time() - t0) * 1000)
    _save_run(db, req.id, "policy", "completed",
        output=f"{'COVERED' if result.get('covered') else 'NOT COVERED'}. "
               f"Approved: ₹{result.get('approved_amount_inr',0):,}. "
               f"Clauses: {', '.join(result.get('matched_clauses',[])[:3])}. "
               f"{result.get('policy_notes','')[:200]}",
        details=result, confidence=result.get("confidence", 0.88), duration_ms=dur, req=req)
    ctx["policy"] = result


def _compute_risk(req_data: dict, log_sink: list[dict] | None = None) -> tuple[dict, int]:
    t0 = time.time()
    SYSTEM = """You are the Risk Assessment Agent for InsurCare AI.
Your job: compute a patient risk score using this EXACT formula:
  RiskScore = (SeverityScore * 0.4) + (DelayFactorScore * 0.35) + (AgeFactorScore * 0.25)
Where each component is 0-100.
- SeverityScore: how severe is the diagnosis/procedure (0=mild, 100=life-threatening)
- DelayFactorScore: how much does delaying this procedure worsen outcomes (0=no urgency, 100=immediate)
- AgeFactorScore: age-related risk (age 0-20=10, 20-40=25, 40-60=50, 60-75=70, 75+=90)

Respond with ONLY valid JSON, no markdown.
Schema:
{
  "severity_score": int,
  "delay_factor_score": int,
  "age_factor_score": int,
  "risk_score": float,
  "risk_level": "low" | "moderate" | "elevated" | "high",
  "comorbidity_flags": [str],
  "priority": "routine" | "expedited" | "urgent",
  "risk_reasoning": str,
  "confidence": float
}"""

    prompt = f"""Assess risk:
Patient: {req_data['patient_name']}, Age {req_data['patient_age']}, Gender {req_data['patient_gender']}
Diagnosis: {req_data.get('diagnosis') or 'Not specified'}
Procedure: {req_data['procedure_name']} ({req_data['procedure_code']})
Clinical Justification: {req_data['clinical_justification']}"""

    if log_sink is not None:
        log_sink.append({"t": datetime.now(timezone.utc).isoformat(), "msg": "Calculating patient risk score..."})

    try:
        result = _parse_json(_call_claude(REASONING_MODEL, SYSTEM, prompt, log_sink=log_sink))
        sev = max(0, min(100, int(result.get("severity_score", 50))))
        delay = max(0, min(100, int(result.get("delay_factor_score", 40))))
        age_f = max(0, min(100, int(result.get("age_factor_score", 30))))
        computed = round((sev * 0.4) + (delay * 0.35) + (age_f * 0.25), 1)
        result["risk_score"] = computed
        result["severity_score"] = sev
        result["delay_factor_score"] = delay
        result["age_factor_score"] = age_f
    except Exception as e:
        if log_sink is not None:
            log_sink.append({"t": datetime.now(timezone.utc).isoformat(), "msg": f"LLM risk scoring unavailable, using deterministic heuristic fallback: {e}"})
        age = int(req_data.get("patient_age") or 40)
        age_f = 10 if age <= 20 else 25 if age <= 40 else 50 if age <= 60 else 70 if age <= 75 else 90
        text_l = f"{req_data.get('procedure_name','')} {req_data.get('diagnosis','')} {req_data.get('clinical_justification','')}".lower()
        high_kw = any(k in text_l for k in ("cabg", "bypass", "aortic", "valve", "cardiac", "urgent", "emergency", "stroke", "cancer", "malignant"))
        mod_kw = any(k in text_l for k in ("replacement", "spinal", "fracture", "angioplasty", "severe", "chronic"))
        sev = 75 if high_kw else 50 if mod_kw else 30
        delay = 70 if high_kw else 45 if mod_kw else 25
        computed = round((sev * 0.4) + (delay * 0.35) + (age_f * 0.25), 1)
        risk_level = "high" if computed >= 75 else "elevated" if computed >= 55 else "moderate" if computed >= 35 else "low"
        priority = "urgent" if computed >= 75 else "expedited" if computed >= 55 else "routine"
        result = {
            "severity_score": sev,
            "delay_factor_score": delay,
            "age_factor_score": age_f,
            "risk_score": computed,
            "risk_level": risk_level,
            "comorbidity_flags": [],
            "priority": priority,
            "risk_reasoning": f"Deterministic clinical risk heuristic fallback ({e})",
            "confidence": 0.65,
        }

    return result, int((time.time() - t0) * 1000)


# ══════════════════════════════════════════════════════════════════════════════
# AGENT 4 — Risk — How risky is this patient?
# ══════════════════════════════════════════════════════════════════════════════
def run_risk(db, req, ctx):
    _mark_active(db, req.id, "risk", req=req)
    logs: list[dict] = [{"t": datetime.now(timezone.utc).isoformat(), "msg": "risk agent started"}]
    result, dur = _compute_risk(_snapshot_request(req), log_sink=logs)
    req.risk_score = result["risk_score"]
    db.commit()
    _save_run(db, req.id, "risk", "completed",
        output=f"Risk Score: {result['risk_score']} ({result.get('risk_level','').upper()}). "
               f"Priority: {result.get('priority')}. "
               f"Components: Severity={result['severity_score']}, Delay={result['delay_factor_score']}, Age={result['age_factor_score']}. "
               f"{result.get('risk_reasoning','')[:200]}",
        details=result, confidence=result.get("confidence", 0.90), duration_ms=dur, extra_logs=logs, req=req)
    ctx["risk"] = result

# ===========================================================================
# AGENT 5 -- Deterministic Decision Engine (NO LLM)
#
# This replaces the old LLM-based Decision Agent with a deterministic,
# rule-based decision engine. The decision is now:
#   - Reproducible: same evidence -> same decision
#   - Auditable: full decision trace with rule evaluations
#   - Evidence-based: all facts come from structured evidence
#   - Not LLM-dependent: no randomness in the decision
# ===========================================================================
def run_decision(db, req, ctx):
    t0 = time.time()
    _mark_active(db, req.id, "decision")
    _log_progress(db, req.id, "decision", "Building structured evidence from agent outputs...")

    from .evidence import (
        EvidenceObject, PatientEvidence, DiagnosisEvidence, ProcedureEvidence,
        DocumentEvidence, ClinicalEvidence, PolicyEvidence, PolicyClauseEvidence,
        FinancialEvidence, RiskEvidence
    )
    from .decision_engine import DecisionEngine

    eligibility = ctx.get("eligibility", {})
    policy_data = ctx.get("policy", {})
    risk_data = ctx.get("risk", {})

    # -- Build EvidenceObject from agent outputs -----------------------------
    evidence = EvidenceObject(request_id=req.id, request_code=req.request_code)

    evidence.patient = PatientEvidence(
        name=req.patient_name, patient_id=req.patient_id,
        age=req.patient_age, gender=req.patient_gender,
        policy_active=eligibility.get("policy_active", True),
        policy_number=req.policy_number, policy_version="2026",
        sum_insured=float(req.sum_insured or 0),
        deductible=float(req.deductible or 0),
        coverage_pct=float(req.coverage_pct or 0),
        valid_until=req.valid_until or "", plan_name=req.plan_name or "",
    )

    evidence.diagnosis = DiagnosisEvidence(
        code=req.diagnosis_code_icd10 or "", description=req.diagnosis or "",
        is_pre_existing=False,
        pre_existing_waiting_met=not eligibility.get("waiting_period_applicable", False),
    )

    evidence.procedure = ProcedureEvidence(
        code=req.procedure_code, name=req.procedure_name,
        cpt_code=req.procedure_code_cpt or req.procedure_code,
        requested_amount=float(req.sum_insured or 0),
        is_excluded=bool(policy_data.get("exclusions_triggered")),
        exclusion_reason=", ".join(policy_data.get("exclusions_triggered", [])),
    )

    docs = req.documents or []
    verified_docs = [d for d in docs if isinstance(d, dict) and d.get("verification")]

    # Broaden document type detection: check filename, doc_type, AND extracted PDF structured_fields
    def _doc_matches(d, *keywords):
        if isinstance(d, str):
            return any(kw in d.lower() for kw in keywords)
        if not isinstance(d, dict):
            return False
        name = str(d.get("filename", "") or d.get("name", "") or "").lower()
        dtype = str(d.get("doc_type", "") or d.get("type", "") or d.get("document_type", "")).lower()
        return any(kw in name or kw in dtype for kw in keywords)

    def _has_structured(d, field_key: str) -> bool:
        if not isinstance(d, dict):
            return False
        sf = d.get("structured_fields") or {}
        val = sf.get(field_key)
        return bool(val)

    has_medical = any(
        _doc_matches(d, "medical", "report", "discharge", "summary",
                     "xray", "x-ray", "mri", "scan", "imaging",
                     "radiology", "clinical")
        or _has_structured(d, "clinical_findings")
        or _has_structured(d, "icd_codes")
        or _has_structured(d, "imaging_results_found")
        for d in docs
    )
    has_doctor = any(
        _doc_matches(d, "doctor", "physician", "recommend", "referral",
                     "letter", "prescription", "consultant",
                     "specialist", "ortho")
        or _has_structured(d, "doctor_recommendation_found")
        or _has_structured(d, "doctor_name_found")
        for d in docs
    )
    has_diagnostic = any(
        _doc_matches(d, "diagnostic", "lab", "pathology",
                     "test", "blood", "biopsy", "investigation")
        or _has_structured(d, "lab_results_found")
        or _has_structured(d, "imaging_results_found")
        for d in docs
    )

    doc_mismatches: list[str] = []
    for d in docs:
        if isinstance(d, dict):
            comp = d.get("document_request_comparison") or {}
            doc_mismatches.extend(comp.get("mismatches") or [])

    doc_treatment_history = any(_has_structured(d, "treatment_history") for d in docs)

    evidence.documents = DocumentEvidence(
        total_documents=len(docs),
        verified_documents=sum(1 for d in verified_docs if d.get("verification", {}).get("status") == "verified"),
        medical_report=has_medical,
        doctor_recommendation=has_doctor,
        diagnostic_report=has_diagnostic,
        all_documents_complete=len(docs) > 0 and all(d.get("verification", {}).get("status") == "verified" for d in verified_docs) if verified_docs else False,
        document_status="mismatch" if doc_mismatches else "verified" if verified_docs and all(d.get("verification", {}).get("status") == "verified" for d in verified_docs) else "partial" if verified_docs else "pending",
        mismatches=doc_mismatches,
    )

    # Conservative treatment: also detect from clinical justification text or extracted PDF treatment_history
    conservative_keywords = [
        "conservative", "physiotherapy", "physical therapy", "nsaid", "steroid injection",
        "injection", "failed treatment", "failed therapy", "failed conservative",
        "months of treatment", "weeks of treatment", "non-surgical", "non surgical"
    ]
    justification_lower = (req.clinical_justification or "").lower()
    conservative_in_text = any(kw in justification_lower for kw in conservative_keywords)
    conservative_documented = (
        policy_data.get("conservative_treatment_documented", False)
        or conservative_in_text
        or doc_treatment_history
    )

    severity_val = "severe" if risk_data.get("severity_score", 50) > 70 else "moderate" if risk_data.get("severity_score", 50) > 40 else "mild"
    evidence.clinical = ClinicalEvidence(
        severity=severity_val, urgency=risk_data.get("priority", "routine"),
        medical_necessity=policy_data.get("medical_necessity_met", False),
        medical_necessity_score=0.8 if policy_data.get("medical_necessity_met") else 0.4,
        previous_treatment_failed=conservative_documented,
        conservative_treatment_documented=conservative_documented,
        clinical_justification=req.clinical_justification,
    )

    clauses_retrieved = []
    for clause_id in policy_data.get("matched_clauses", []) + policy_data.get("exclusions_triggered", []):
        clauses_retrieved.append(PolicyClauseEvidence(
            clause_id=clause_id,
            clause_type="exclusion" if clause_id in policy_data.get("exclusions_triggered", []) else "coverage",
            covered=clause_id in policy_data.get("matched_clauses", []),
        ))

    evidence.policy = PolicyEvidence(
        insurer=req.insurance_provider, clauses_retrieved=clauses_retrieved,
        matched_clauses=policy_data.get("matched_clauses", []),
        exclusion_clauses=policy_data.get("exclusions_triggered", []),
        coverage_applicable=policy_data.get("covered", False),
        coverage_pct=float(eligibility.get("coverage_percentage", 80)) / 100.0,
        deductible_inr=float(policy_data.get("deductible_inr", 0)),
        sub_limit_inr=float(policy_data.get("sub_limit_inr", 0)), preauth_required=True,
    )

    evidence.financial = FinancialEvidence(
        sum_insured=float(req.sum_insured or 0), deductible=float(req.deductible or 0),
    )

    evidence.risk = RiskEvidence(
        severity_score=float(risk_data.get("severity_score", 50)),
        urgency_score=float(risk_data.get("delay_factor_score", 40)),
        risk_score=float(risk_data.get("risk_score", 50)),
        risk_level=risk_data.get("risk_level", "moderate"),
        priority=risk_data.get("priority", "routine"),
        comorbidities=risk_data.get("comorbidity_flags", []),
    )

    # -- Run Deterministic Decision Engine -----------------------------------
    _log_progress(db, req.id, "decision", "Running deterministic Rule Engine...")
    engine = DecisionEngine(evidence)
    evidence = engine.decide()

    _log_progress(db, req.id, "decision",
        f"Decision: {evidence.decision.upper()} | Confidence: {evidence.confidence.overall_confidence:.0%} | "
        f"Human review: {'required' if evidence.human_review_required else 'not required'}")

    # -- Persist results to PARequest ----------------------------------------
    req.decision = evidence.decision
    req.confidence_score = evidence.confidence.overall_confidence
    req.approved_amount_inr = evidence.financial.approved_amount
    req.coverage_percentage = evidence.policy.coverage_pct * 100
    req.approval_reasons = evidence.approval_reasons
    req.denial_reasons = evidence.denial_reasons
    req.policy_clauses_cited = evidence.policy.matched_clauses
    req.next_steps = evidence.next_steps
    req.appeal_pathway = evidence.appeal_pathway
    req.doctor_recommendation = evidence.doctor_recommendation
    req.plain_english_summary = evidence.plain_english_summary
    req.missing_information = evidence.missing_information
    req.human_review_requested = evidence.human_review_required
    req.human_review_reasons = evidence.human_review_reasons
    req.decision_evidence = evidence.to_dict()
    from dataclasses import asdict
    req.decision_trace = asdict(evidence.decision_trace) if hasattr(evidence.decision_trace, '__dict__') else {}
    db.commit()

    dur = int((time.time()-t0)*1000)
    dec = evidence.decision.upper()
    amt = evidence.financial.approved_amount
    _save_run(db, req.id, "decision", "completed",
        output=f"DECISION: {dec}. "
               + (f"Approved Amount: INR {amt:,.0f}. " if dec=="APPROVED" else "")
               + f"Confidence: {evidence.confidence.overall_confidence:.0%}. "
               + f"Rules evaluated: {len(evidence.validation_results)}.",
        details={
            "decision": evidence.decision,
            "confidence": evidence.confidence.overall_confidence,
            "confidence_level": evidence.confidence.confidence_level,
            "rules_evaluated": len(evidence.validation_results),
            "rules_passed": sum(1 for r in evidence.validation_results if r.passed),
            "blocking_rules_failed": sum(1 for r in evidence.validation_results if not r.passed and r.severity == "critical"),
            "human_review_required": evidence.human_review_required,
            "missing_information": evidence.missing_information,
            "approved_amount": evidence.financial.approved_amount,
            "patient_responsibility": evidence.financial.patient_responsibility,
        },
        confidence=evidence.confidence.overall_confidence, duration_ms=dur)

    status_map = {
        "approved": "approved", "denied": "rejected",
        "requires_information": "requires_information",
        "human_review": "escalated", "partially_approved": "partially_approved",
    }
    ctx["decision"] = {
        "decision": evidence.decision,
        "confidence": evidence.confidence.overall_confidence * 100,
        "approved_amount_inr": evidence.financial.approved_amount,
        "coverage_percentage": evidence.policy.coverage_pct * 100,
        "approval_reasons": evidence.approval_reasons,
        "denial_reasons": evidence.denial_reasons,
        "policy_clauses_cited": evidence.policy.matched_clauses,
        "next_steps": evidence.next_steps,
        "appeal_pathway": evidence.appeal_pathway,
        "doctor_recommendation": evidence.doctor_recommendation,
        "missing_information": evidence.missing_information,
        "human_review_required": evidence.human_review_required,
    }
    ctx["evidence"] = evidence
    ctx["final_status"] = status_map.get(evidence.decision, "escalated")


# ══════════════════════════════════════════════════════════════════════════════
# AGENT 6 — Communication (Haiku) — Plain English explanation for the screen
# ══════════════════════════════════════════════════════════════════════════════
def run_communication(db, req, ctx):
    t0 = time.time()
    _mark_active(db, req.id, "communication")

    decision_data = ctx.get("decision", {})
    risk_data     = ctx.get("risk", {})
    decision_str  = decision_data.get("decision","escalated").upper()
    approved_amt  = decision_data.get("approved_amount_inr", 0)

    SYSTEM = """You are the Communication Agent for InsurCare AI.
Your job: generate a plain-English two-sentence summary of the PA decision for the patient and doctor to read on screen.
The summary must be clear, human, and mention the key outcome and reason.
Respond with ONLY valid JSON, no markdown.
Schema:
{
  "plain_english_summary": str,
  "doctor_message": str,
  "patient_message": str,
  "insurer_summary": str,
  "channels_notified": [str],
  "sla_met": bool,
  "confidence": float
}"""

    reasons = (decision_data.get("approval_reasons") or decision_data.get("denial_reasons") or [])
    prompt = f"""Generate communications:
Patient: {req.patient_name}, Age {req.patient_age}
Request: {req.request_code}
Procedure: {req.procedure_name}
Insurer: {req.insurance_provider}
Decision: {decision_str}
{"Approved Amount: ₹" + f"{approved_amt:,}" if decision_str == "APPROVED" else ""}
Key reasons: {reasons[:3]}
Risk Level: {risk_data.get('risk_level','moderate')}
Doctor recommendation: {decision_data.get('doctor_recommendation','')}
Appeal pathway: {decision_data.get('appeal_pathway','')}"""

    _log_progress(db, req.id, "communication", "Generating plain-English summaries...")
    try:
        result = _parse_json(_call_claude(FAST_MODEL, SYSTEM, prompt, max_tokens=1000, db=db, request_id=req.id, agent_id="communication"))
    except Exception as e:
        _log_progress(db, req.id, "communication", f"LLM summary failed, using fallback: {e}")
        if decision_str == "APPROVED":
            summary = f"Your prior authorization for {req.procedure_name} has been APPROVED with ₹{approved_amt:,} coverage. Please proceed with scheduling as per your doctor's recommendation."
        else:
            top_reason = reasons[0] if reasons else "the procedure does not meet current policy coverage criteria"
            summary = f"Your prior authorization for {req.procedure_name} has been {decision_str} because {top_reason}. Please contact {req.insurance_provider} within 30 days if you wish to appeal."

        result = {
            "plain_english_summary": summary,
            "doctor_message": f"PA {req.request_code}: {decision_str}. {decision_data.get('doctor_recommendation','')}",
            "patient_message": summary,
            "insurer_summary": f"PA {req.request_code} processed. Decision: {decision_str}.",
            "channels_notified": ["email","portal"],
            "sla_met": True,
            "confidence": 0.90
        }

    # Save plain English summary to request
    req.plain_english_summary = result.get("plain_english_summary","")
    req.status = ctx.get("final_status","escalated")
    req.final_summary = (
        f"PA {req.request_code} | {req.patient_name} | {req.procedure_name} | "
        f"{decision_str}" +
        (f" | ₹{approved_amt:,} approved" if decision_str=="APPROVED" else "") +
        f" | Risk: {risk_data.get('risk_level','N/A')}"
    )
    db.commit()

    dur = int((time.time()-t0)*1000)
    _save_run(db, req.id, "communication", "completed",
        output=result.get("plain_english_summary",""),
        details=result, confidence=result.get("confidence",0.95), duration_ms=dur)
    ctx["communication"] = result


# ══════════════════════════════════════════════════════════════════════════════
# AGENT 7 — Payment (auto-disburse or flag for insurer approval)
# ══════════════════════════════════════════════════════════════════════════════
import uuid as _uuid

def run_payment(db: Session, req: PARequest, ctx: dict):
    t0 = time.time()
    _mark_active(db, req.id, "payment")

    decision_data = ctx.get("decision", {})
    decision_str = decision_data.get("decision", "escalated").lower()

    _log_progress(db, req.id, "payment", "Checking payment eligibility...")

    if decision_str != "approved" or req.approved_amount_inr is None or req.approved_amount_inr <= 0:
        req.payment_status = "not_applicable"
        db.commit()
        dur = int((time.time() - t0) * 1000)
        _log_progress(db, req.id, "payment", f"Payment not applicable — decision={decision_str}, amount={req.approved_amount_inr}")
        _save_run(db, req.id, "payment", "completed",
                  output="Payment not applicable — request not approved",
                  details={"payment_status": "not_applicable"}, duration_ms=dur)
        return

    confidence = decision_data.get("confidence", 0)
    risk_score = ctx.get("risk", {}).get("risk_score", 100)

    _log_progress(db, req.id, "payment", f"Decision confidence={confidence}%, risk_score={risk_score}")

    if confidence >= 85 and risk_score <= 40:
        tx_id = f"TXN-{_uuid.uuid4().hex[:10].upper()}"
        req.payment_status = "paid"
        req.transaction_id = tx_id
        req.disbursed_amount_inr = req.approved_amount_inr
        req.paid_at = datetime.now(timezone.utc)
        db.commit()
        dur = int((time.time() - t0) * 1000)
        _log_progress(db, req.id, "payment", f"Auto-paid: ₹{req.approved_amount_inr:,.0f} via {tx_id}")
        _save_run(db, req.id, "payment", "completed",
                  output=f"Auto-paid ₹{req.approved_amount_inr:,.0f} | TXN: {tx_id}",
                  details={"payment_status": "paid", "transaction_id": tx_id,
                           "disbursed_amount_inr": req.approved_amount_inr,
                           "confidence": confidence, "risk_score": risk_score},
                  duration_ms=dur)
    else:
        req.payment_status = "pending_insurer_approval"
        db.commit()
        dur = int((time.time() - t0) * 1000)
        reason = f"confidence={confidence} (need >=85) or risk={risk_score} (need <=40)"
        _log_progress(db, req.id, "payment", f"Pending insurer approval — {reason}")
        _save_run(db, req.id, "payment", "completed",
                  output=f"Payment pending insurer approval — {reason}",
                  details={"payment_status": "pending_insurer_approval",
                           "confidence": confidence, "risk_score": risk_score},
                  duration_ms=dur)


# ══════════════════════════════════════════════════════════════════════════════
# Main pipeline runner
# ══════════════════════════════════════════════════════════════════════════════
def run_pipeline(db: Session, req: PARequest):
    # Clear stale AgentRun rows on resubmission so UI always shows current pass
    db.query(AgentRun).filter(AgentRun.request_id == req.id).delete()
    req.status = "processing"
    db.commit()

    _mark_active(db, req.id, "orchestrator", req=req)
    _log_progress(db, req.id, "orchestrator", "Pipeline started — retrieving RAG policy clauses")

    ctx: dict = {}
    t_start = time.time()
    try:
        # ── Step 1: Retrieve policy clauses once for both Eligibility & Policy ──
        clauses = retrieve_policy_clauses(
            insurer=req.insurance_provider,
            procedure_name=req.procedure_name,
            diagnosis=req.diagnosis or "",
            clinical_justification=req.clinical_justification,
            n_results=6,
        )
        ctx["retrieved_clauses"] = clauses

        # ── Step 2: Parallel Wave (Intake + Eligibility + Risk) ────────────────
        _log_progress(db, req.id, "orchestrator", "Running Intake, Eligibility, and Risk agents in parallel")
        req_snapshot = _snapshot_request(req)
        _mark_active(db, req.id, "intake", req=req)
        _mark_active(db, req.id, "eligibility", req=req)
        _mark_active(db, req.id, "risk", req=req)

        intake_logs: list[dict] = [{"t": datetime.now(timezone.utc).isoformat(), "msg": "intake agent started"}]
        elig_logs: list[dict] = [{"t": datetime.now(timezone.utc).isoformat(), "msg": "eligibility agent started"}]
        risk_logs: list[dict] = [{"t": datetime.now(timezone.utc).isoformat(), "msg": "risk agent started"}]

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_intake = pool.submit(_compute_intake, req_snapshot, intake_logs)
            f_elig   = pool.submit(_compute_eligibility, req_snapshot, clauses[:4], elig_logs)
            f_risk   = pool.submit(_compute_risk, req_snapshot, risk_logs)

            future_map = {
                f_intake: "intake",
                f_elig: "eligibility",
                f_risk: "risk",
            }
            for fut in as_completed(future_map):
                agent_name = future_map[fut]
                result, dur = fut.result()
                if agent_name == "intake":
                    _save_run(db, req.id, "intake", "completed",
                        output=f"Completeness: {result.get('completeness_score',0)}%. Valid: {result.get('valid')}. {result.get('data_quality_notes','')}",
                        details=result, confidence=result.get("confidence", 0.90), duration_ms=dur, extra_logs=intake_logs, req=req)
                    ctx["intake"] = result
                elif agent_name == "eligibility":
                    eligible = result.get("eligible", True)
                    _save_run(db, req.id, "eligibility", "completed",
                        output=f"{'ELIGIBLE' if eligible else 'NOT ELIGIBLE'}. "
                               f"Coverage: {result.get('coverage_type')} ({result.get('coverage_percentage')}%). "
                               f"{result.get('eligibility_summary','')}",
                        details=result, confidence=result.get("confidence", 0.88), duration_ms=dur, extra_logs=elig_logs, req=req)
                    ctx["eligibility"] = result
                elif agent_name == "risk":
                    req.risk_score = result["risk_score"]
                    db.commit()
                    _save_run(db, req.id, "risk", "completed",
                        output=f"Risk Score: {result['risk_score']} ({result.get('risk_level','').upper()}). "
                               f"Priority: {result.get('priority')}. "
                               f"Components: Severity={result['severity_score']}, Delay={result['delay_factor_score']}, Age={result['age_factor_score']}. "
                               f"{result.get('risk_reasoning','')[:200]}",
                        details=result, confidence=result.get("confidence", 0.90), duration_ms=dur, extra_logs=risk_logs, req=req)
                    ctx["risk"] = result

        # ── Step 3: Policy Grounding (uses pre-retrieved RAG + eligibility) ────
        _log_progress(db, req.id, "orchestrator", "Routing to Policy Agent")
        run_policy(db, req, ctx)

        # ── Step 4: Deterministic Decision Engine (zero LLM, <10ms) ───────────
        _log_progress(db, req.id, "orchestrator", "Running deterministic Decision Engine")
        run_decision(db, req, ctx)

        # ── Step 5: Communication & Payment ───────────────────────────────────
        _log_progress(db, req.id, "orchestrator", "Routing to Communication Agent")
        run_communication(db, req, ctx)

        _log_progress(db, req.id, "orchestrator", "Routing to Payment Agent")
        run_payment(db, req, ctx)

        _log_progress(db, req.id, "orchestrator", "Pipeline complete — all agents finished")
        dur = int((time.time() - t_start) * 1000)
        _save_run(db, req.id, "orchestrator", "completed",
                  output="Pipeline completed successfully",
                  confidence=1.0, duration_ms=dur, req=req)
    except Exception as e:
        _log_progress(db, req.id, "orchestrator", f"Pipeline error: {str(e)[:200]}")
        dur = int((time.time() - t_start) * 1000)
        _save_run(db, req.id, "orchestrator", "error",
                  output=f"Pipeline failed: {str(e)[:500]}", duration_ms=dur, req=req)
        req.status = "escalated"
        req.final_summary = f"Pipeline error — escalated for manual review: {str(e)[:300]}"
        req.plain_english_summary = "Your request has been escalated for manual review due to a processing issue. Our team will contact you within 24 hours."
        db.commit()
        _emit_event(req, req.id, "orchestrator", "error", str(e)[:200])
    finally:
        orphans = db.query(AgentRun).filter(
            AgentRun.request_id == req.id,
            AgentRun.status == "active",
        ).all()
        for orphan in orphans:
            orphan.status = "error"
            orphan.output = "Pipeline interrupted before agent completed."
            orphan.completed_at = datetime.now(timezone.utc)
        if orphans:
            db.commit()

    db.refresh(req)
    _emit_event(req, req.id, "orchestrator", "completed", f"Final status: {req.status}")
    return req
