import { useEffect, useState } from 'react';
import {
  Clock, CheckCircle2, XCircle, AlertTriangle, TrendingUp, FileText,
  ArrowRight, Loader2, Shield, Building2, AlertCircle, Upload, Eye,
  Bell, Terminal, ShieldAlert,
} from 'lucide-react';
import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid } from 'recharts';
import { Link } from 'react-router-dom';
import DashboardLayout from '@/components/DashboardLayout';
import StatCard from '@/components/StatCard';
import StatusBadge from '@/components/StatusBadge';
import { Button } from '@/components/ui/button';
import { useToast } from '@/hooks/use-toast';
import { api } from '@/lib/api';
import { useAuth } from '@/contexts/AuthContext';
import LiveAgentPanel from '@/components/LiveAgentPanel';

const WELCOME: Record<string, { title: string; subtitle: (u: any) => string; icon: any; color: string }> = {
  hospital: {
    title: 'Hospital Dashboard',
    subtitle: u => `Welcome, ${u?.full_name}. ${u?.can_submit ? 'Submit and manage' : 'View'} PA requests for ${u?.hospital || 'your hospital'}.`,
    icon: Building2, color: 'text-blue-500',
  },
  insurer: {
    title: 'Insurer Dashboard',
    subtitle: u => `Welcome, ${u?.full_name}. Review PA claims submitted to ${u?.company_name || 'your company'}.`,
    icon: Shield, color: 'text-purple-500',
  },
};

function getProcessingSeconds(req: any): number | null {
  const runs = req?.agent_runs || [];
  const orch = runs.find((r: any) => r.agent_id === 'orchestrator' && r.duration_ms);
  if (orch?.duration_ms) return Math.round(orch.duration_ms / 1000);
  const sumMs = runs.reduce((acc: number, r: any) => acc + (r.duration_ms || 0), 0);
  if (sumMs > 0) return Math.round(sumMs / 1000);
  if (req?.created_at && req?.updated_at && !['pending', 'processing', 'resubmitted'].includes(req.status)) {
    return Math.max(1, Math.round((new Date(req.updated_at).getTime() - new Date(req.created_at).getTime()) / 1000));
  }
  return null;
}

export default function DashboardPage() {
  const { user, isHospital, canSubmit, isInsurer } = useAuth();
  const { toast } = useToast();
  const [requests, setRequests] = useState<any[]>([]);
  const [analytics, setAnalytics] = useState<any>(null);
  const [weeklyData, setWeeklyData] = useState<any[]>([]);
  const [notifications, setNotifications] = useState<any[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [selectedClaimId, setSelectedClaimId] = useState<number | null>(null);
  const [approvingId, setApprovingId] = useState<number | null>(null);

  const fetchDashboardData = (fullRefresh: boolean = true) => {
    const calls: Promise<any>[] = [
      api.listRequests(),
      api.unreadNotificationCount(),
    ];
    if (fullRefresh) {
      calls.push(api.analytics(), api.analyticsWeekly(), api.listNotifications());
    }
    Promise.all(calls)
      .then(([reqs, unread, stats, weekly, notifs]) => {
        setRequests(reqs);
        setUnreadCount(unread.count);
        if (fullRefresh) {
          setAnalytics(stats);
          setWeeklyData(weekly);
          setNotifications(notifs);
        }
      })
      .catch(console.error)
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    fetchDashboardData(true);
  }, []);

  const hasActiveRequests = requests.some(r =>
    r.status === 'processing' || r.status === 'pending' || r.status === 'resubmitted'
  );

  useEffect(() => {
    const ms = hasActiveRequests ? 5000 : 25000;
    const interval = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return;
      fetchDashboardData(!hasActiveRequests);
    }, ms);
    return () => clearInterval(interval);
  }, [hasActiveRequests]);

  const role = user?.role || 'hospital';
  const welcome = WELCOME[role] || WELCOME.hospital;
  const WelcomeIcon = welcome.icon;

  // Derived counts from single DB source (analytics + requests)
  const total = analytics?.total_requests ?? requests.length;
  const approved = analytics?.by_status?.approved ?? requests.filter(r => r.status === 'approved').length;
  const rejected = (analytics?.by_status?.rejected ?? 0) + (analytics?.by_status?.denied ?? 0);
  const processing = requests.filter(r => r.status === 'processing' || r.status === 'pending' || r.status === 'resubmitted').length;
  const requiresInfo = analytics?.by_status?.requires_information ?? requests.filter(r => r.status === 'requires_information').length;
  const escalated = (analytics?.by_status?.escalated ?? 0) + (analytics?.by_status?.human_review ?? 0);
  const approvalRate = analytics?.approval_rate ?? (total > 0 ? Math.round((approved / total) * 100) : 0);
  const avgProcessingTime = analytics?.avg_processing_seconds ?? 0;
  const pendingPayment = requests.filter(r => r.payment_status === 'pending_insurer_approval').length;
  const disputed = requests.filter(r => r.disputed).length;
  const appeals = requests.filter(r => r.appeal_status === 'submitted').length;

  const actionRequired = requests.filter(r =>
    r.status === 'requires_information' ||
    r.status === 'appeal_submitted' ||
    (r.status === 'rejected' && !r.appeal_status)
  );

  const reviewQueue = requests.filter(r =>
    r.status === 'human_review' ||
    r.status === 'escalated' ||
    r.status === 'pending' ||
    r.status === 'processing' ||
    r.status === 'resubmitted' ||
    r.status === 'appeal_submitted'
  );

  const featuredClaim = requests.find(r => r.id === selectedClaimId) || requests[0] || null;

  const handleMarkAllRead = async () => {
    await api.markAllNotificationsRead();
    setUnreadCount(0);
    setNotifications(prev => prev.map(n => ({ ...n, is_read: true })));
  };

  const handleQuickApprove = async (claim: any) => {
    setApprovingId(claim.id);
    try {
      if (claim.status === 'approved' && claim.payment_status === 'pending_insurer_approval') {
        await api.approvePayment(claim.id);
        toast({ title: 'Payment Approved', description: `${claim.request_code} payment disbursed.` });
      } else {
        await api.insurerDecision(claim.id, 'approved', 'Approved by insurer from dashboard.');
        toast({ title: 'Claim Approved', description: `${claim.request_code} has been approved.` });
      }
      fetchDashboardData(true);
    } catch (e: any) {
      toast({ title: 'Action failed', description: e?.message || 'Unable to approve', variant: 'destructive' });
    } finally {
      setApprovingId(null);
    }
  };

  return (
    <DashboardLayout>
      <div className="space-y-8 animate-slide-up">
        {/* Header */}
        <div className="flex items-center justify-between flex-wrap gap-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-muted flex items-center justify-center">
              <WelcomeIcon className={`w-5 h-5 ${welcome.color}`} />
            </div>
            <div>
              <h1 className="text-2xl font-bold text-foreground">{welcome.title}</h1>
              <p className="text-muted-foreground text-sm">{welcome.subtitle(user)}</p>
            </div>
          </div>
          <div className="flex items-center gap-3">
            {unreadCount > 0 && (
              <div className="relative">
                <Bell className="w-5 h-5 text-muted-foreground" />
                <span className="absolute -top-1 -right-1 w-4 h-4 bg-destructive text-white text-[10px] font-bold rounded-full flex items-center justify-center">{unreadCount}</span>
              </div>
            )}
            <Link to="/requests">
              <Button variant="outline" size="sm" className="gap-1.5">
                All {isInsurer ? 'Claims' : 'Requests'} <ArrowRight className="w-3.5 h-3.5" />
              </Button>
            </Link>
            {isHospital && canSubmit && (
              <Link to="/submit">
                <Button className="gradient-accent text-secondary-foreground border-0 gap-2">
                  <FileText className="w-4 h-4" /> New PA Request
                </Button>
              </Link>
            )}
          </div>
        </div>

        {loading ? (
          <div className="flex items-center justify-center h-40">
            <Loader2 className="w-7 h-7 animate-spin text-secondary" />
          </div>
        ) : (
          <>
            {/* ════════════════════════════════════════════════════════════════ */}
            {/* HOSPITAL DASHBOARD — Outcome & Next Steps Only                  */}
            {/* ════════════════════════════════════════════════════════════════ */}
            {isHospital && (
              <>
                <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
                  <StatCard title="Total Requests" value={total} icon={FileText} />
                  <StatCard title="Processing" value={processing} icon={Clock} variant="accent" />
                  <StatCard title="Approved" value={approved} icon={CheckCircle2} variant="success" />
                  <StatCard title="Denied" value={rejected} icon={XCircle} />
                  <StatCard title="Approval Rate" value={`${approvalRate}%`} icon={TrendingUp} variant="success" />
                  <StatCard title="Avg Turnaround" value={avgProcessingTime > 0 ? `${avgProcessingTime}s` : '—'} icon={Clock} variant="accent" />
                </div>

                {/* Role-Specific Hospital Claim Status Card */}
                {featuredClaim && (
                  <div className="bg-card rounded-2xl p-6 shadow-card border border-border/60 space-y-5">
                    <div className="flex items-start justify-between flex-wrap gap-3">
                      <div>
                        <p className="text-xs font-semibold text-muted-foreground uppercase tracking-wider">Claim Status</p>
                        <div className="flex items-center gap-3 mt-1">
                          <h2 className="text-2xl font-black font-mono text-success">{featuredClaim.request_code}</h2>
                          <StatusBadge status={featuredClaim.status} />
                        </div>
                        <p className="text-xs text-muted-foreground mt-1">
                          {featuredClaim.hospital_name || user?.hospital || 'Hospital'} · Submitted claim · {featuredClaim.procedure_name}
                        </p>
                      </div>
                      <div className="flex items-center gap-2">
                        {requests.length > 1 && (
                          <select
                            value={featuredClaim.id}
                            onChange={(e) => setSelectedClaimId(Number(e.target.value))}
                            className="rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs font-mono"
                          >
                            {requests.slice(0, 15).map((r: any) => (
                              <option key={r.id} value={r.id}>{r.request_code} — {r.patient_name}</option>
                            ))}
                          </select>
                        )}
                        <Link to={`/result/${featuredClaim.id}`}>
                          <Button size="sm" variant="outline" className="gap-1.5 text-xs">
                            <Eye className="w-3.5 h-3.5" /> View Details
                          </Button>
                        </Link>
                      </div>
                    </div>

                    <div className="grid grid-cols-2 gap-4 pt-2 border-t border-border/50">
                      <div>
                        <p className="text-xs text-muted-foreground">Requested Amount</p>
                        <p className="text-xl font-bold text-foreground mt-0.5">
                          ₹{Number(featuredClaim.sum_insured || 0).toLocaleString('en-IN')}
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-muted-foreground">Approved Amount</p>
                        <p className="text-xl font-bold text-success mt-0.5">
                          ₹{Number(featuredClaim.approved_amount_inr || 0).toLocaleString('en-IN')}
                        </p>
                      </div>
                    </div>

                    <div className="pt-3 border-t border-border/50 space-y-2.5">
                      <p className="text-sm font-semibold text-foreground">Processing Result</p>
                      {(() => {
                        const runs = featuredClaim.agent_runs || [];
                        const eligDone = runs.some((r: any) => r.agent_id === 'eligibility' && r.status === 'completed');
                        const polDone = runs.some((r: any) => r.agent_id === 'policy' && r.status === 'completed');
                        const decDone = !['pending', 'processing', 'resubmitted'].includes(featuredClaim.status);
                        return (
                          <div className="space-y-2 text-sm">
                            <div className="flex items-center gap-2.5">
                              {eligDone ? <CheckCircle2 className="w-4 h-4 text-success shrink-0" /> : <Clock className="w-4 h-4 text-muted-foreground shrink-0" />}
                              <span className="text-foreground">{eligDone ? 'Eligibility verified' : 'Eligibility verification in progress'}</span>
                            </div>
                            <div className="flex items-center gap-2.5">
                              {polDone ? <CheckCircle2 className="w-4 h-4 text-success shrink-0" /> : <Clock className="w-4 h-4 text-muted-foreground shrink-0" />}
                              <span className="text-foreground">{polDone ? 'Policy validation completed' : 'Policy validation pending'}</span>
                            </div>
                            <div className="flex items-center gap-2.5">
                              {decDone ? <CheckCircle2 className="w-4 h-4 text-success shrink-0" /> : <Clock className="w-4 h-4 text-muted-foreground shrink-0" />}
                              <span className="text-foreground">{decDone ? 'Insurer decision received' : 'Awaiting insurer decision'}</span>
                            </div>
                          </div>
                        );
                      })()}
                    </div>

                    <div className="pt-3 border-t border-border/50">
                      <p className="text-sm font-semibold text-foreground mb-1">Insurer Remarks</p>
                      <p className="text-sm text-muted-foreground leading-relaxed">
                        {featuredClaim.info_request_message ||
                          featuredClaim.human_review_notes ||
                          featuredClaim.plain_english_summary ||
                          'Claim submitted and queued for automated verification.'}
                      </p>
                    </div>
                  </div>
                )}

                {actionRequired.length > 0 && (
                  <div className="bg-warning/5 rounded-2xl p-6 border border-warning/20">
                    <div className="flex items-center gap-2 mb-4">
                      <AlertCircle className="w-5 h-5 text-warning" />
                      <h3 className="font-bold text-foreground">Action Required</h3>
                      <span className="ml-auto text-xs font-semibold text-warning bg-warning/10 px-2 py-1 rounded-full">{actionRequired.length} items</span>
                    </div>
                    <div className="space-y-3">
                      {actionRequired.map((req: any) => (
                        <div key={req.id} className="flex items-center justify-between p-4 rounded-xl bg-white/60 border border-border/50">
                          <div className="flex-1">
                            <div className="flex items-center gap-2 mb-1">
                              <span className="text-sm font-mono font-medium text-secondary">{req.request_code}</span>
                              <StatusBadge status={req.status} />
                            </div>
                            <p className="text-sm text-foreground">{req.procedure_name}</p>
                            <p className="text-xs text-muted-foreground mt-1">
                              {req.status === 'requires_information' && req.missing_information?.length > 0
                                ? `Missing: ${req.missing_information.join(', ')}`
                                : req.status === 'requires_information' && req.info_request_message
                                ? `Insurer: ${req.info_request_message}`
                                : req.status === 'appeal_submitted'
                                ? 'Appeal submitted — awaiting insurer review'
                                : 'Decision available — consider appeal'}
                            </p>
                          </div>
                          <div className="flex gap-2 ml-4">
                            <Link to={`/result/${req.id}`}>
                              <Button size="sm" variant="outline" className="gap-1">
                                {req.status === 'requires_information' ? <><Upload className="w-3.5 h-3.5" /> Upload & Resubmit</> : <><Eye className="w-3.5 h-3.5" /> View</>}
                              </Button>
                            </Link>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="grid lg:grid-cols-3 gap-6">
                  <div className="lg:col-span-2 bg-card rounded-2xl p-6 shadow-card">
                    <h3 className="font-semibold text-foreground mb-4">Weekly PA Decisions</h3>
                    <ResponsiveContainer width="100%" height={260}>
                      <BarChart data={weeklyData} barGap={2}>
                        <CartesianGrid strokeDasharray="3 3" stroke="hsl(220,13%,91%)" />
                        <XAxis dataKey="day" tick={{ fontSize: 12, fill: 'hsl(220,10%,46%)' }} />
                        <YAxis allowDecimals={false} tick={{ fontSize: 12, fill: 'hsl(220,10%,46%)' }} />
                        <Tooltip contentStyle={{ borderRadius: '12px', border: 'none', boxShadow: '0 10px 25px -5px rgba(0,0,0,.1)' }} />
                        <Bar dataKey="approved" fill="hsl(142,71%,45%)" radius={[4,4,0,0]} name="Approved" />
                        <Bar dataKey="denied" fill="hsl(0,72%,51%)" radius={[4,4,0,0]} name="Denied" />
                        <Bar dataKey="review" fill="hsl(38,92%,50%)" radius={[4,4,0,0]} name="Review" />
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                  <div className="bg-card rounded-2xl p-6 shadow-card">
                    <div className="flex items-center justify-between mb-4">
                      <h3 className="font-semibold text-foreground">Notifications</h3>
                      {unreadCount > 0 && (
                        <button onClick={handleMarkAllRead} className="text-xs text-secondary hover:underline">Mark all read</button>
                      )}
                    </div>
                    <div className="space-y-2 max-h-64 overflow-y-auto">
                      {notifications.length === 0 ? (
                        <p className="text-sm text-muted-foreground">No notifications yet.</p>
                      ) : (
                        notifications.slice(0, 10).map((n: any) => (
                          <Link key={n.id} to={n.request_id ? `/result/${n.request_id}` : '#'}
                            className={`block p-3 rounded-xl text-sm transition-colors ${n.is_read ? 'bg-muted/30' : 'bg-secondary/5 border border-secondary/10'}`}>
                            <p className="font-medium text-foreground">{n.title}</p>
                            <p className="text-xs text-muted-foreground mt-0.5 line-clamp-2">{n.message}</p>
                          </Link>
                        ))
                      )}
                    </div>
                  </div>
                </div>
              </>
            )}

            {/* ════════════════════════════════════════════════════════════════ */}
            {/* INSURER DASHBOARD — Detailed Decision-Making & Agent Trace      */}
            {/* ════════════════════════════════════════════════════════════════ */}
            {isInsurer && (
              <>
                {user?.is_verified === false && (
                  <div className="bg-warning/10 border border-warning/30 rounded-2xl p-4 flex items-start gap-3">
                    <AlertCircle className="w-5 h-5 text-warning mt-0.5 shrink-0" />
                    <div>
                      <p className="text-sm font-semibold text-foreground">Account Pending Verification</p>
                      <p className="text-xs text-muted-foreground mt-0.5">
                        Your insurer account must be verified by a hospital administrator before you can approve, deny, request info, or disburse payments.
                      </p>
                    </div>
                  </div>
                )}

                <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                  <StatCard title="Total Claims" value={total} icon={FileText} />
                  <StatCard title="Pending Review" value={reviewQueue.length} icon={Clock} variant="accent" />
                  <StatCard title="AI Approved" value={approved} icon={CheckCircle2} variant="success" />
                  <StatCard title="AI Denied" value={rejected} icon={XCircle} />
                  {escalated > 0 && <StatCard title="Human Review" value={escalated} icon={AlertTriangle} />}
                  {requiresInfo > 0 && <StatCard title="Info Required" value={requiresInfo} icon={AlertCircle} />}
                  {pendingPayment > 0 && <StatCard title="Pending Payment" value={pendingPayment} icon={TrendingUp} />}
                  {(disputed + appeals) > 0 && <StatCard title="Disputes/Appeals" value={disputed + appeals} icon={ShieldAlert} />}
                </div>

                {/* Role-Specific Insurer Claim Details Card */}
                {featuredClaim && (
                  <div className="bg-card rounded-2xl p-6 shadow-card border border-border/60 space-y-5">
                    <div className="flex items-center justify-between flex-wrap gap-3">
                      <div className="flex items-center gap-3">
                        <h2 className="text-lg font-bold text-foreground font-mono">
                          Claim Details – {featuredClaim.request_code}
                        </h2>
                        <span className="text-xs font-semibold px-2.5 py-1 rounded-full bg-success/10 text-success border border-success/20">
                          {['pending', 'processing', 'resubmitted'].includes(featuredClaim.status) ? 'Processing' : 'Processed'}
                        </span>
                      </div>
                      {requests.length > 1 && (
                        <select
                          value={featuredClaim.id}
                          onChange={(e) => setSelectedClaimId(Number(e.target.value))}
                          className="rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs font-mono"
                        >
                          {requests.slice(0, 15).map((r: any) => (
                            <option key={r.id} value={r.id}>{r.request_code} — {r.patient_name}</option>
                          ))}
                        </select>
                      )}
                    </div>

                    <div className="grid grid-cols-2 md:grid-cols-4 gap-4 pb-4 border-b border-border/50">
                      <div>
                        <p className="text-xs text-muted-foreground">Hospital</p>
                        <p className="text-sm font-bold text-foreground mt-0.5">{featuredClaim.hospital_name || 'Hospital'}</p>
                      </div>
                      <div>
                        <p className="text-xs text-muted-foreground">Claim Amount</p>
                        <p className="text-sm font-bold text-foreground mt-0.5">
                          ₹{Number(featuredClaim.approved_amount_inr || featuredClaim.sum_insured || 0).toLocaleString('en-IN')}
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-muted-foreground">Processing Time</p>
                        <p className="text-sm font-bold text-foreground mt-0.5">
                          {getProcessingSeconds(featuredClaim) !== null ? `${getProcessingSeconds(featuredClaim)} seconds` : '—'}
                        </p>
                      </div>
                      <div>
                        <p className="text-xs text-muted-foreground">Risk Score</p>
                        <p className="text-sm font-bold text-foreground mt-0.5">
                          {featuredClaim.risk_score != null ? `${Math.round(featuredClaim.risk_score)}/100` : '—'}
                        </p>
                      </div>
                    </div>

                    <div className="pb-4 border-b border-border/50">
                      <p className="text-sm font-semibold text-foreground mb-2.5">Agent Execution Summary</p>
                      <ul className="space-y-1.5 text-sm text-muted-foreground list-disc list-inside">
                        {[
                          { id: 'intake', label: 'Claim Intake', passText: 'Completed' },
                          { id: 'eligibility', label: 'Eligibility', passText: 'Passed' },
                          { id: 'policy', label: 'Policy Validation', passText: 'Passed' },
                          { id: 'risk', label: 'Risk Assessment', passText: 'Completed' },
                          { id: 'decision', label: 'Decision Agent', passText: 'Completed' },
                        ].map(item => {
                          const run = (featuredClaim.agent_runs || []).find((r: any) => r.agent_id === item.id);
                          const state = !run ? 'Pending' : run.status === 'completed' ? item.passText : run.status === 'error' ? 'Error' : 'Running';
                          return (
                            <li key={item.id}>
                              <span className="text-foreground font-medium">{item.label}</span> – {state}
                            </li>
                          );
                        })}
                      </ul>
                    </div>

                    <div className="space-y-3">
                      <p className="text-sm font-semibold text-foreground">Final Recommendation</p>
                      <div className="flex items-center gap-2">
                        <span className={`text-xs font-bold px-3 py-1 rounded-full ${
                          featuredClaim.decision === 'approved'
                            ? 'bg-success/15 text-success border border-success/30'
                            : featuredClaim.decision === 'denied'
                            ? 'bg-destructive/15 text-destructive border border-destructive/30'
                            : 'bg-warning/15 text-warning border border-warning/30'
                        }`}>
                          {featuredClaim.decision === 'approved'
                            ? 'AUTO APPROVE'
                            : featuredClaim.decision === 'denied'
                            ? 'DENY'
                            : featuredClaim.status === 'requires_information'
                            ? 'INFO REQUIRED'
                            : 'HUMAN REVIEW'}
                        </span>
                      </div>
                      <p className="text-xs text-muted-foreground">
                        {featuredClaim.approval_reasons?.[0] ||
                          featuredClaim.denial_reasons?.[0] ||
                          featuredClaim.human_review_reasons?.[0] ||
                          featuredClaim.plain_english_summary ||
                          'Awaiting pipeline completion.'}
                      </p>
                      <div className="grid grid-cols-2 gap-3 pt-1">
                        <Button
                          variant="secondary"
                          disabled={
                            approvingId === featuredClaim.id ||
                            user?.is_verified === false ||
                            (featuredClaim.status === 'approved' && featuredClaim.payment_status !== 'pending_insurer_approval')
                          }
                          onClick={() => handleQuickApprove(featuredClaim)}
                        >
                          {approvingId === featuredClaim.id ? <Loader2 className="w-4 h-4 animate-spin mr-1" /> : null}
                          {featuredClaim.status === 'approved' && featuredClaim.payment_status === 'pending_insurer_approval'
                            ? 'Approve Payment'
                            : featuredClaim.status === 'approved'
                            ? 'Approved'
                            : 'Approve'}
                        </Button>
                        <Link to={`/result/${featuredClaim.id}`}>
                          <Button variant="outline" className="w-full">View Report</Button>
                        </Link>
                      </div>
                    </div>
                  </div>
                )}

                <LiveAgentPanel
                  allowSelectClaim={true}
                  compact={true}
                  title="Live AI Agent Pipeline & Terminal Trace"
                />

                {reviewQueue.length > 0 && (
                  <div className="bg-card rounded-2xl p-6 shadow-card">
                    <div className="flex items-center gap-2 mb-4">
                      <Clock className="w-5 h-5 text-secondary" />
                      <h3 className="font-bold text-foreground">Review Queue</h3>
                      <span className="ml-auto text-xs font-semibold text-secondary bg-secondary/10 px-2 py-1 rounded-full">{reviewQueue.length} items</span>
                    </div>
                    <div className="space-y-3">
                      {reviewQueue.slice(0, 10).map((req: any) => (
                        <div key={req.id} className="flex items-center justify-between p-4 rounded-xl bg-muted/30 border border-border/50">
                          <div className="flex-1">
                            <div className="flex items-center gap-2 mb-1">
                              <span className="text-sm font-mono font-medium text-secondary">{req.request_code}</span>
                              <StatusBadge status={req.status} />
                              {req.risk_score > 70 && <span className="text-xs font-semibold text-destructive bg-destructive/10 px-2 py-0.5 rounded-full">HIGH RISK</span>}
                            </div>
                            <p className="text-sm text-foreground">{req.procedure_name} — {req.patient_name}</p>
                            <p className="text-xs text-muted-foreground mt-0.5">
                              Confidence: {req.confidence_score ? `${Math.round(req.confidence_score * 100)}%` : '—'}
                              {' · Risk: '}{req.risk_score ? Math.round(req.risk_score) : '—'}
                              {req.status === 'appeal_submitted' ? ' · APPEAL' : ''}
                            </p>
                          </div>
                          <div className="flex items-center gap-2 ml-4">
                            <Link to={`/pipeline/${req.id}`}>
                              <Button size="sm" variant="outline" className="gap-1 border-secondary/30 text-secondary hover:bg-secondary/10 text-xs">
                                <Terminal className="w-3.5 h-3.5" /> Live Logs
                              </Button>
                            </Link>
                            <Link to={`/result/${req.id}`}>
                              <Button size="sm" className="gradient-accent text-secondary-foreground border-0 gap-1 text-xs">
                                Review <ArrowRight className="w-3.5 h-3.5" />
                              </Button>
                            </Link>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="bg-card rounded-2xl p-6 shadow-card">
                  <h3 className="font-semibold text-foreground mb-4">Weekly Claims</h3>
                  <ResponsiveContainer width="100%" height={260}>
                    <BarChart data={weeklyData} barGap={2}>
                      <CartesianGrid strokeDasharray="3 3" stroke="hsl(220,13%,91%)" />
                      <XAxis dataKey="day" tick={{ fontSize: 12, fill: 'hsl(220,10%,46%)' }} />
                      <YAxis allowDecimals={false} tick={{ fontSize: 12, fill: 'hsl(220,10%,46%)' }} />
                      <Tooltip contentStyle={{ borderRadius: '12px', border: 'none', boxShadow: '0 10px 25px -5px rgba(0,0,0,.1)' }} />
                      <Bar dataKey="approved" fill="hsl(142,71%,45%)" radius={[4,4,0,0]} name="Approved" />
                      <Bar dataKey="denied" fill="hsl(0,72%,51%)" radius={[4,4,0,0]} name="Denied" />
                      <Bar dataKey="review" fill="hsl(38,92%,50%)" radius={[4,4,0,0]} name="Review" />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              </>
            )}
          </>
        )}
      </div>
    </DashboardLayout>
  );
}
