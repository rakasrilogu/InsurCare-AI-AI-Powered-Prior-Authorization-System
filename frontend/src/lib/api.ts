import { z } from "zod";

const BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

function authHeaders() {
  const t = localStorage.getItem("token");
  return t ? { Authorization: `Bearer ${t}` } : {};
}

async function request<T>(path: string, opts: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...opts,
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(),
      ...(opts.headers || {}),
    },
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = j.detail || JSON.stringify(j); } catch {}
    throw new Error(msg);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

// ── Zod schemas ────────────────────────────────────────────────────────────────

export const AuthResponseSchema = z.object({
  access_token: z.string(),
});
export type AuthResponse = z.infer<typeof AuthResponseSchema>;

export const UserSchema = z.object({
  id: z.number(),
  email: z.string().email(),
  full_name: z.string(),
  role: z.string().optional(),
  can_submit: z.boolean().optional().default(false),
  hospital: z.string().nullable().optional(),
  company_name: z.string().nullable().optional(),
  specialization: z.string().nullable().optional(),
  is_verified: z.boolean().optional(),
});
export type User = z.infer<typeof UserSchema>;

export const AgentRunSchema = z.object({
  id: z.number(),
  agent_id: z.string(),
  status: z.string(),
  output: z.string().nullable().optional(),
  details: z.record(z.unknown()).nullable().optional(),
  confidence: z.number().nullable().optional(),
  duration_ms: z.number().nullable().optional(),
  started_at: z.string(),
  completed_at: z.string().nullable().optional(),
});
export type AgentRun = z.infer<typeof AgentRunSchema>;

export const PARequestSchema = z.object({
  id: z.number(),
  request_code: z.string(),
  patient_name: z.string(),
  patient_id: z.string(),
  patient_age: z.number(),
  patient_gender: z.string(),
  insurance_provider: z.string(),
  policy_number: z.string(),
  plan_name: z.string().nullable().optional(),
  sum_insured: z.number().nullable().optional(),
  deductible: z.number().nullable().optional(),
  coverage_pct: z.number().nullable().optional(),
  valid_until: z.string().nullable().optional(),
  procedure_name: z.string(),
  procedure_code: z.string(),
  diagnosis: z.string().nullable(),
  clinical_justification: z.string(),
  documents: z.array(z.any()),
  status: z.string(),
  decision: z.string().nullable(),
  confidence_score: z.number().nullable(),
  risk_score: z.number().nullable(),
  final_summary: z.string().nullable(),
  approved_amount_inr: z.number().nullable().optional(),
  coverage_percentage: z.number().nullable().optional(),
  approval_reasons: z.array(z.string()).default([]),
  denial_reasons: z.array(z.string()).default([]),
  policy_clauses_cited: z.array(z.string()).default([]),
  next_steps: z.array(z.string()).default([]),
  appeal_pathway: z.string().nullable().optional(),
  doctor_recommendation: z.string().nullable().optional(),
  plain_english_summary: z.string().nullable().optional(),
  decision_evidence: z.record(z.unknown()).nullable().optional(),
  decision_trace: z.record(z.unknown()).nullable().optional(),
  human_review_requested: z.boolean().optional().default(false),
  human_review_reasons: z.array(z.string()).default([]),
  human_reviewer_id: z.number().nullable().optional(),
  human_review_notes: z.string().nullable().optional(),
  human_review_decision: z.string().nullable().optional(),
  human_reviewed_at: z.string().nullable().optional(),
  missing_information: z.array(z.string()).default([]),
  payment_status: z.string().optional().default('not_applicable'),
  transaction_id: z.string().nullable().optional(),
  disbursed_amount_inr: z.number().nullable().optional(),
  paid_at: z.string().nullable().optional(),
  disputed: z.boolean().optional().default(false),
  dispute_reason: z.string().nullable().optional(),
  created_at: z.string(),
  updated_at: z.string(),
  hospital_name: z.string().nullable().optional(),
  agent_runs: z.array(AgentRunSchema).default([]),
});
export type PARequest = z.infer<typeof PARequestSchema>;

export const AnalyticsSummarySchema = z.object({
  total_requests: z.number(),
  by_status: z.record(z.number()),
  avg_confidence: z.number().optional().default(0),
  avg_risk: z.number().optional().default(0),
  avg_processing_seconds: z.number().optional().default(0),
  total_approved_amount_inr: z.number().optional().default(0),
  approval_rate: z.number().optional().default(0),
  denial_rate: z.number().optional().default(0),
  auto_decision_rate: z.number().optional(),
  document_completeness_rate: z.number().optional().default(0),
  sla_compliance_rate: z.number().optional().default(0),
  insurer_distribution: z.array(z.object({
    name: z.string(),
    count: z.number(),
    value: z.number(),
  })).optional().default([]),
  processing_time_trend: z.array(z.object({
    day: z.string(),
    seconds: z.number(),
  })).optional().default([]),
});
export type AnalyticsSummary = z.infer<typeof AnalyticsSummarySchema>;

export const AnalyticsWeeklyItemSchema = z.object({
  day: z.string(),
  approved: z.number(),
  denied: z.number(),
  review: z.number(),
});
export type AnalyticsWeeklyItem = z.infer<typeof AnalyticsWeeklyItemSchema>;

export const AuditLogSchema = z.object({
  id: z.number(),
  user_id: z.number().nullable(),
  user_email: z.string().nullable(),
  user_role: z.string().nullable(),
  action: z.string(),
  resource_type: z.string(),
  resource_id: z.number().nullable(),
  detail: z.string().nullable(),
  ip_address: z.string().nullable(),
  created_at: z.string().nullable(),
});

export type AuditLog = z.infer<typeof AuditLogSchema>;

// ── Validated request helper ───────────────────────────────────────────────────

async function requestValidated<T>(
  schema: z.ZodType<T>,
  path: string,
  opts: RequestInit = {}
): Promise<T> {
  const raw = await request<unknown>(path, opts);
  const parsed = schema.safeParse(raw);
  if (!parsed.success) {
    console.warn(`API response validation failed for ${path}:`, parsed.error.flatten());
    // Return raw cast — validation errors are logged but non-fatal in prod
    return raw as T;
  }
  return parsed.data;
}

// ── API surface ────────────────────────────────────────────────────────────────

export const api = {
  signup: (d: {
    email: string; password: string; confirm_password: string;
    full_name: string; role?: string;
    hospital?: string; company_name?: string; specialization?: string;
  }) =>
    requestValidated(AuthResponseSchema, "/api/auth/signup", {
      method: "POST",
      body: JSON.stringify(d),
    }),

  login: (d: { email: string; password: string }) =>
    requestValidated(AuthResponseSchema, "/api/auth/login", {
      method: "POST",
      body: JSON.stringify(d),
    }),

  me: () => requestValidated(UserSchema, "/api/auth/me"),

  createRequest: (d: {
    patient_name: string; patient_id: string; patient_age: number;
    patient_gender: string; insurance_provider: string; policy_number: string;
    plan_name?: string; sum_insured?: number; deductible?: number;
    coverage_pct?: number; valid_until?: string; procedure_name: string;
    procedure_code: string; diagnosis?: string; clinical_justification: string;
    documents?: string[];
  }) =>
    requestValidated(PARequestSchema, "/api/requests", {
      method: "POST",
      body: JSON.stringify(d),
    }),

  listRequests: () =>
    requestValidated(z.array(PARequestSchema), "/api/requests"),

  getRequest: (id: number | string) =>
    requestValidated(PARequestSchema, `/api/requests/${id}`),

  analytics: () =>
    requestValidated(AnalyticsSummarySchema, "/api/analytics/summary"),

  analyticsWeekly: () =>
    requestValidated(z.array(AnalyticsWeeklyItemSchema), "/api/analytics/weekly"),

  approvePayment: (id: number | string) =>
    requestValidated(PARequestSchema, `/api/requests/${id}/approve-payment`, { method: "POST" }),

  disputeRequest: (id: number | string, reason: string) =>
    requestValidated(PARequestSchema, `/api/requests/${id}/dispute`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),

  listAuditLogs: (params?: { action?: string; resource_type?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.action) qs.set("action", params.action);
    if (params?.resource_type) qs.set("resource_type", params.resource_type);
    if (params?.limit) qs.set("limit", String(params.limit));
    const query = qs.toString();
    return requestValidated(z.array(AuditLogSchema), `/api/audit${query ? "?" + query : ""}`);
  },

  verifyDocuments: async (requestId: number | string, files: File[]) => {
    const form = new FormData();
    for (const f of files) form.append("files", f);
    const res = await fetch(`${BASE}/api/requests/${requestId}/verify-documents`, {
      method: "POST",
      headers: { ...authHeaders() },
      body: form,
    });
    if (!res.ok) {
      let msg = res.statusText;
      try { const j = await res.json(); msg = j.detail || JSON.stringify(j); } catch {}
      throw new Error(msg);
    }
    return res.json();
  },

  submitHumanReview: (id: number | string, decision: string, notes: string, approvedAmount?: number) =>
    requestValidated(PARequestSchema, `/api/requests/${id}/human-review`, {
      method: "POST",
      body: JSON.stringify({ decision, notes, approved_amount_inr: approvedAmount }),
    }),

  getDecisionTrace: (id: number | string) =>
    request<Record<string, unknown>>(`/api/requests/${id}/decision-trace`),

  requestInfo: (id: number | string, message: string, missingDocuments: string[]) =>
    requestValidated(PARequestSchema, `/api/requests/${id}/request-info`, {
      method: "POST",
      body: JSON.stringify({ message, missing_documents: missingDocuments }),
    }),

  resubmitRequest: (id: number | string) =>
    requestValidated(PARequestSchema, `/api/requests/${id}/resubmit`, { method: "POST" }),

  submitAppeal: (id: number | string, reason: string, explanation: string = "") =>
    requestValidated(PARequestSchema, `/api/requests/${id}/appeal`, {
      method: "POST",
      body: JSON.stringify({ reason, additional_explanation: explanation }),
    }),

  reviewAppeal: (id: number | string, decision: string, notes: string = "") =>
    requestValidated(PARequestSchema, `/api/requests/${id}/review-appeal`, {
      method: "POST",
      body: JSON.stringify({ decision, notes }),
    }),

  insurerDecision: (id: number | string, decision: string, reason: string = "", approvedAmount?: number) =>
    requestValidated(PARequestSchema, `/api/requests/${id}/insurer-decision`, {
      method: "POST",
      body: JSON.stringify({ decision, reason, approved_amount_inr: approvedAmount }),
    }),

  listNotifications: (unreadOnly: boolean = false) =>
    request<any[]>(`/api/notifications${unreadOnly ? '?unread_only=true' : ''}`),

  unreadNotificationCount: () =>
    request<{ count: number }>("/api/notifications/unread-count"),

  markNotificationRead: (id: number) =>
    request<any>(`/api/notifications/${id}/read`, { method: "POST" }),

  markAllNotificationsRead: () =>
    request<any>("/api/notifications/read-all", { method: "POST" }),
};
