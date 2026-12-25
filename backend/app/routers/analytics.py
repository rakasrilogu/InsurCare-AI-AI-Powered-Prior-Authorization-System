from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import func
from ..database import get_db
from ..models.pa_request import PARequest
from ..models.agent_run import AgentRun
from ..models.user import User
from ..security import get_current_user

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


def _role_filter(q, user, db):
    """Apply role-based visibility filter to a PARequest query."""
    if user.role == "hospital":
        if user.hospital:
            hospital_user_ids = [
                u.id for u in db.query(User).filter(
                    User.role == "hospital",
                    User.hospital == user.hospital
                ).all()
            ]
            return q.filter(PARequest.user_id.in_(hospital_user_ids)) if hospital_user_ids else q.filter(False)
        return q.filter(False)
    elif user.role == "insurer":
        if user.company_name:
            return q.filter(PARequest.insurance_provider == user.company_name)
        return q.filter(False)
    return q.filter(False)


@router.get("/summary")
def summary(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    q = _role_filter(db.query(PARequest), user, db)
    rows = q.options(selectinload(PARequest.agent_runs)).order_by(PARequest.created_at.desc()).all()

    total = len(rows)
    by_status: dict[str, int] = {}
    conf_vals: list[float] = []
    risk_vals: list[float] = []
    proc_seconds_list: list[float] = []
    insurer_counts: dict[str, int] = {}
    total_approved_inr = 0.0
    auto_decided_count = 0
    docs_complete_count = 0
    sla_met_count = 0

    for r in rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
        if r.confidence_score is not None:
            conf_vals.append(float(r.confidence_score))
        if r.risk_score is not None:
            risk_vals.append(float(r.risk_score))
        if r.insurance_provider:
            insurer_counts[r.insurance_provider] = insurer_counts.get(r.insurance_provider, 0) + 1
        if r.status in ("approved", "partially_approved") and r.approved_amount_inr:
            total_approved_inr += float(r.approved_amount_inr)
        if r.status in ("approved", "rejected", "denied") and not r.human_review_requested and r.human_reviewer_id is None:
            auto_decided_count += 1
        if r.documents and len(r.documents) > 0:
            docs_complete_count += 1

        # Real processing time from orchestrator/agent_runs duration_ms
        orch = next((ar for ar in (r.agent_runs or []) if ar.agent_id == "orchestrator" and ar.duration_ms), None)
        if orch and orch.duration_ms:
            sec = round(orch.duration_ms / 1000.0, 2)
        else:
            agent_ms = sum((ar.duration_ms or 0) for ar in (r.agent_runs or []))
            if agent_ms > 0:
                sec = round(agent_ms / 1000.0, 2)
            elif r.created_at and r.updated_at and r.status not in ("pending", "processing"):
                sec = round(max(0.0, (r.updated_at - r.created_at).total_seconds()), 2)
            else:
                sec = None
        if sec is not None:
            proc_seconds_list.append(sec)
            if sec <= 120.0:
                sla_met_count += 1

    approved_cnt = by_status.get("approved", 0) + by_status.get("partially_approved", 0)
    denied_cnt = by_status.get("rejected", 0) + by_status.get("denied", 0)

    avg_conf = round(sum(conf_vals) / len(conf_vals), 2) if conf_vals else 0.0
    avg_risk = round(sum(risk_vals) / len(risk_vals), 2) if risk_vals else 0.0
    avg_proc_sec = round(sum(proc_seconds_list) / len(proc_seconds_list), 1) if proc_seconds_list else 0.0

    insurer_distribution = [
        {
            "name": name,
            "count": cnt,
            "value": round((cnt / total) * 100, 1) if total > 0 else 0.0,
        }
        for name, cnt in sorted(insurer_counts.items(), key=lambda x: -x[1])
    ]

    # Real processing time trend over last 7 days from DB
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
    DAY_ABBR = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    day_durations: dict[str, list[float]] = {}
    for r in rows:
        if not r.created_at:
            continue
        created = r.created_at if r.created_at.tzinfo else r.created_at.replace(tzinfo=timezone.utc)
        if created < start:
            continue
        dkey = str(created.date())
        orch = next((ar for ar in (r.agent_runs or []) if ar.agent_id == "orchestrator" and ar.duration_ms), None)
        if orch and orch.duration_ms:
            day_durations.setdefault(dkey, []).append(round(orch.duration_ms / 1000.0, 2))
        else:
            agent_ms = sum((ar.duration_ms or 0) for ar in (r.agent_runs or []))
            if agent_ms > 0:
                day_durations.setdefault(dkey, []).append(round(agent_ms / 1000.0, 2))

    processing_time_trend = []
    for i in range(7):
        d = (start + timedelta(days=i)).date()
        vals = day_durations.get(str(d), [])
        processing_time_trend.append({
            "day": DAY_ABBR[d.weekday()],
            "seconds": round(sum(vals) / len(vals), 1) if vals else 0.0,
        })

    result = {
        "total_requests": total,
        "by_status": by_status,
        "avg_processing_seconds": avg_proc_sec,
        "total_approved_amount_inr": round(total_approved_inr, 2),
        "approval_rate": round((approved_cnt / total) * 100) if total > 0 else 0,
        "denial_rate": round((denied_cnt / total) * 100) if total > 0 else 0,
        "document_completeness_rate": round((docs_complete_count / total) * 100) if total > 0 else 0,
        "sla_compliance_rate": round((sla_met_count / len(proc_seconds_list)) * 100) if proc_seconds_list else 0,
        "insurer_distribution": insurer_distribution,
        "processing_time_trend": processing_time_trend,
    }

    # Role-scoped fields: only insurers see internal AI confidence, risk, and auto-decision rates
    if user.role == "insurer":
        result["avg_confidence"] = avg_conf
        result["avg_risk"] = avg_risk
        result["auto_decision_rate"] = round((auto_decided_count / total) * 100) if total > 0 else 0
    else:
        result["avg_confidence"] = 0.0
        result["avg_risk"] = 0.0

    return result


@router.get("/weekly")
def weekly(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """
    Returns per-day decision counts for the past 7 days (today inclusive).
    Shape: [{ day: "Mon", approved: N, denied: N, review: N }, ...]
    """
    now   = datetime.now(timezone.utc)
    start = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)

    q = _role_filter(db.query(PARequest), user, db)
    rows = (
        q
        .filter(PARequest.created_at >= start)
        .with_entities(
            func.date(PARequest.created_at).label("day"),
            PARequest.status,
            func.count().label("cnt"),
        )
        .group_by("day", PARequest.status)
        .all()
    )

    counts: dict[str, dict] = {}
    for row in rows:
        d = str(row.day)
        if d not in counts:
            counts[d] = {"approved": 0, "denied": 0, "review": 0}
        status = row.status
        if status in ("approved", "partially_approved"):
            counts[d]["approved"] += row.cnt
        elif status in ("rejected", "denied"):
            counts[d]["denied"] += row.cnt
        elif status in ("escalated", "processing", "pending", "resubmitted", "human_review", "requires_information", "appeal_submitted"):
            counts[d]["review"] += row.cnt

    DAY_ABBR = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    result = []
    for i in range(7):
        date = (start + timedelta(days=i)).date()
        key  = str(date)
        day_label = DAY_ABBR[date.weekday()]
        entry = counts.get(key, {"approved": 0, "denied": 0, "review": 0})
        result.append({"day": day_label, **entry})

    return result
