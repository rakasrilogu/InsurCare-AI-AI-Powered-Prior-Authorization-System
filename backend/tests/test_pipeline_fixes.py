"""
Unit tests for pipeline performance & workflow fixes:
- Gemini API payload uses "role" (not "ro0le")
- Single RAG retrieval reused across Eligibility + Policy
- Parallel Stage 1 execution & clean AgentRun replacement on resubmission
- Document verification & structured field matching in run_decision
"""
from unittest.mock import patch, MagicMock
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.pa_request import PARequest
from app.models.agent_run import AgentRun
from app.models.user import User
from app.agents import orchestrator
from app.services.document_verification import compare_document_to_request

TEST_DB_URL = "sqlite:///./test_shared.db"


def _db():
    engine = create_engine(TEST_DB_URL, connect_args={"check_same_thread": False})
    return sessionmaker(bind=engine)()


def test_call_claude_payload_uses_valid_role_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-123")
    from app.config import settings
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key-123")

    captured = {}

    def fake_post(url, params=None, json=None, headers=None):
        captured["url"] = url
        captured["json"] = json
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]
        }
        return resp

    monkeypatch.setattr(orchestrator._HTTP_CLIENT, "post", fake_post)
    out = orchestrator._call_claude("gemini-2.5-flash", "sys", "hello")
    assert out == '{"ok": true}'
    assert captured["json"]["contents"][0]["role"] == "user"
    assert "ro0le" not in captured["json"]["contents"][0]


def test_compare_document_to_request_handles_icd_and_patient_name():
    extracted = {
        "icd_codes": ["M17.11"],
        "cpt_codes": ["CPT-27447"],
        "patient_name_found": False,
        "doctor_recommendation_found": True,
    }
    req_data = {
        "diagnosis_code": "M17.11",
        "procedure_code": "CPT-27447",
        "patient_name": "Priya Sharma",
    }
    comp = compare_document_to_request(
        extracted, req_data, extracted_text="Patient: Priya Sharma diagnosed with M17.11"
    )
    assert any("M17.11" in m for m in comp["matches"])
    assert any("Patient name found" in m for m in comp["matches"])
    assert comp["mismatches"] == []


def test_run_pipeline_single_rag_parallel_and_clears_stale_runs(monkeypatch):
    db = _db()
    user = db.query(User).first()
    if not user:
        user = User(
            email="pipe-test@test.com",
            full_name="Pipe Test",
            role="hospital",
            can_submit=True,
            hospital="Pipe Hospital",
            hashed_password="x",
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    req = PARequest(
        request_code="PA-PIPE-TEST-1",
        user_id=user.id,
        patient_name="Priya Sharma",
        patient_id="P-PIPE-1",
        patient_age=54,
        patient_gender="Female",
        insurance_provider="Star Health",
        policy_number="SH-2026-001",
        sum_insured=500000,
        deductible=10000,
        coverage_pct=80,
        valid_until="2027-03-31",
        procedure_name="Total Knee Replacement",
        procedure_code="CPT-27447",
        diagnosis="M17.11",
        clinical_justification=(
            "Severe primary osteoarthritis for 18 months; failed physiotherapy and NSAIDs conservative treatment."
        ),
        documents=[
            {
                "filename": "scan1.pdf",
                "verification": {"status": "verified", "issues": []},
                "structured_fields": {
                    "icd_codes": ["M17.11"],
                    "clinical_findings": ["Severe OA"],
                    "doctor_recommendation_found": True,
                    "imaging_results_found": True,
                    "treatment_history": ["Failed physiotherapy"],
                },
                "document_request_comparison": {"matches": ["Patient name found"], "mismatches": []},
            }
        ],
    )
    db.add(req)
    db.commit()
    db.refresh(req)

    # Seed a stale AgentRun from a prior run to verify resubmission cleanup
    db.add(AgentRun(request_id=req.id, agent_id="intake", status="completed", output="STALE_RUN"))
    db.commit()

    rag_calls = []

    def fake_rag(**kwargs):
        rag_calls.append(kwargs)
        return [
            {
                "clause_id": "SH-4.3",
                "clause_type": "coverage",
                "covered": True,
                "coverage_pct": 0.80,
                "deductible_inr": 0.0,
                "sub_limit_inr": 0.0,
                "waiting_days": 0,
                "preauth_required": True,
                "similarity": 0.91,
                "text": "Star Health Clause 4.3 — Orthopaedic Surgical Coverage.",
            }
        ]

    def fake_claude(model, system, user_msg, **kwargs):
        if "Intake Agent" in system:
            return '{"valid": true, "completeness_score": 100, "missing_fields": [], "extracted": {}, "data_quality_notes": "ok", "confidence": 0.95}'
        if "Eligibility Agent" in system:
            return '{"eligible": true, "policy_active": true, "ineligibility_reasons": [], "coverage_type": "full", "coverage_percentage": 80, "sum_insured_inr": 500000, "waiting_period_applicable": false, "waiting_period_reason": "", "network_hospital": true, "eligibility_summary": "Eligible", "confidence": 0.92}'
        if "Policy Agent" in system:
            return '{"covered": true, "coverage_basis": "SH-4.3", "matched_clauses": ["SH-4.3"], "exclusions_triggered": [], "medical_necessity_met": true, "medical_necessity_evidence": "Failed conservative tx", "conservative_treatment_required": true, "conservative_treatment_documented": true, "approved_amount_inr": 0, "coverage_limit_inr": 0, "uncovered_amount_inr": 0, "policy_notes": "Covered", "confidence": 0.93}'
        if "Risk Assessment Agent" in system:
            return '{"severity_score": 50, "delay_factor_score": 40, "age_factor_score": 50, "risk_score": 46.5, "risk_level": "moderate", "comorbidity_flags": [], "priority": "routine", "risk_reasoning": "Moderate", "confidence": 0.90}'
        return '{"plain_english_summary": "Approved.", "doctor_message": "Approved.", "patient_message": "Approved.", "insurer_summary": "Approved.", "channels_notified": ["portal"], "sla_met": true, "confidence": 0.95}'

    with patch("app.agents.orchestrator.retrieve_policy_clauses", side_effect=fake_rag), \
         patch("app.agents.orchestrator._call_claude", side_effect=fake_claude):
        orchestrator.run_pipeline(db, req)

    db.refresh(req)
    # Single RAG query shared across Eligibility & Policy
    assert len(rag_calls) == 1
    assert req.status == "approved"
    assert req.decision == "approved"
    # Stale run removed; exactly one intake run exists
    intake_runs = [r for r in req.agent_runs if r.agent_id == "intake"]
    assert len(intake_runs) == 1
    assert intake_runs[0].output != "STALE_RUN"
    db.close()
