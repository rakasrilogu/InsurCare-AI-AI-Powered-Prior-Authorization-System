import { useState, useEffect, useCallback, useRef } from 'react';
import { useNavigate, Link } from 'react-router-dom';
import { motion, AnimatePresence } from 'framer-motion';
import {
  CheckCircle2, XCircle, AlertTriangle, Cpu, FileInput,
  ShieldCheck, BookOpen, Brain, MessageSquare, Loader2, RotateCcw,
  Terminal, DollarSign, ExternalLink, Activity, ArrowRight,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { api } from '@/lib/api';

export const AGENTS = [
  { id: 'intake',         name: 'Intake',         icon: FileInput },
  { id: 'eligibility',    name: 'Eligibility',    icon: ShieldCheck },
  { id: 'policy',         name: 'Policy',         icon: BookOpen },
  { id: 'risk',           name: 'Risk',           icon: AlertTriangle },
  { id: 'decision',       name: 'Decision',       icon: Brain },
  { id: 'communication',  name: 'Communication',  icon: MessageSquare },
  { id: 'payment',        name: 'Payment',        icon: DollarSign },
];

export const AGENT_META: Record<string, { name: string; tag: string; dot: string }> = {
  orchestrator:  { name: 'ORCHESTRATOR',  tag: 'text-zinc-400',    dot: 'bg-zinc-400' },
  intake:        { name: 'INTAKE',        tag: 'text-emerald-400', dot: 'bg-emerald-400' },
  eligibility:   { name: 'ELIGIBILITY',   tag: 'text-green-400',   dot: 'bg-green-400' },
  policy:        { name: 'POLICY',        tag: 'text-sky-400',     dot: 'bg-sky-400' },
  risk:          { name: 'RISK',          tag: 'text-amber-400',   dot: 'bg-amber-400' },
  decision:      { name: 'DECISION',      tag: 'text-purple-400',  dot: 'bg-purple-400' },
  communication: { name: 'COMMUNICATION', tag: 'text-pink-400',    dot: 'bg-pink-400' },
  payment:       { name: 'PAYMENT',       tag: 'text-emerald-400', dot: 'bg-emerald-400' },
};

const STATUS_COLORS: Record<string, string> = {
  idle:      'border-border bg-card/60',
  active:    'border-secondary bg-secondary/10 ring-2 ring-secondary/30',
  completed: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-600',
  error:     'border-destructive/30 bg-destructive/10 text-destructive',
};

/* ── Agent pill (top bar) ── */
function AgentPill({ agent, run }: { agent: typeof AGENTS[0]; run?: any }) {
  const status = run?.status || 'idle';
  const Icon = agent.icon;
  return (
    <div
      data-agent={agent.id}
      className={`flex items-center gap-2 px-3.5 py-2 rounded-xl border text-xs transition-all ${
        STATUS_COLORS[status] || STATUS_COLORS.idle
      }`}
    >
      {status === 'active' ? (
        <Loader2 className="w-3.5 h-3.5 text-secondary animate-spin shrink-0" />
      ) : status === 'completed' ? (
        <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
      ) : status === 'error' ? (
        <XCircle className="w-3.5 h-3.5 text-destructive shrink-0" />
      ) : (
        <Icon className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
      )}
      <span className="font-semibold whitespace-nowrap text-foreground">{agent.name}</span>
      {run?.duration_ms != null && status === 'completed' && (
        <span className="text-[10px] font-mono text-muted-foreground ml-0.5">
          {(run.duration_ms / 1000).toFixed(1)}s
        </span>
      )}
    </div>
  );
}

/* ── Log filter tabs ── */
function LogTabs({
  active,
  counts,
  onChange,
}: {
  active: string;
  counts: Record<string, number>;
  onChange: (tab: string) => void;
}) {
  const tabs = ['ALL', 'ORCHESTRATOR', 'INTAKE', 'ELIGIBILITY', 'POLICY', 'RISK', 'DECISION', 'COMMUNICATION', 'PAYMENT'];
  return (
    <div className="flex gap-1 overflow-x-auto pb-1 scrollbar-hide">
      {tabs.map((tab) => {
        const key = tab.toLowerCase();
        const n = key === 'all' ? Object.values(counts).reduce((a, b) => a + b, 0) : counts[key] || 0;
        return (
          <button
            key={tab}
            onClick={() => onChange(key)}
            className={`px-2.5 py-1 rounded-md text-[11px] font-semibold whitespace-nowrap transition-colors ${
              active === key
                ? 'bg-foreground text-background shadow-xs'
                : 'bg-muted/50 text-muted-foreground hover:bg-muted hover:text-foreground'
            }`}
          >
            {tab}{n > 0 ? ` (${n})` : ''}
          </button>
        );
      })}
    </div>
  );
}

/* ── Single log line ── */
function LogLine({ entry }: { entry: { t: string; msg: string; agent: string } }) {
  const meta = AGENT_META[entry.agent] || {
    name: entry.agent ? entry.agent.toUpperCase() : 'AGENT',
    tag: 'text-zinc-300',
    dot: 'bg-zinc-400',
  };
  return (
    <div className="flex gap-2.5 items-start py-1 px-3 rounded hover:bg-white/5 transition-colors font-mono">
      <span className="text-zinc-500 shrink-0 tabular-nums text-[11px] mt-px">
        {entry.t?.length >= 19 ? entry.t.slice(11, 19) : entry.t || '--:--:--'}
      </span>
      <span className={`shrink-0 font-bold text-[10px] mt-px tracking-wider ${meta.tag}`}>
        {meta.name}
      </span>
      <span className="text-zinc-200 text-xs leading-relaxed break-words flex-1">
        {entry.msg}
      </span>
    </div>
  );
}

/* ── Log stream ── */
function LogStream({
  logs,
  heightCls = 'h-[360px]',
}: {
  logs: { t: string; msg: string; agent: string }[];
  heightCls?: string;
}) {
  const endRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [logs.length]);

  return (
    <div className={`bg-zinc-950 rounded-xl border border-zinc-800 ${heightCls} overflow-y-auto font-mono text-[11px] leading-relaxed p-2 scrollbar-thin`}>
      {logs.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-full text-zinc-500 text-xs gap-2 py-8">
          <Terminal className="w-5 h-5 text-zinc-600 animate-pulse" />
          <span>Waiting for agent events to stream...</span>
        </div>
      ) : (
        logs.map((l, i) => <LogLine key={i} entry={l} />)
      )}
      <div ref={endRef} />
    </div>
  );
}

interface LiveAgentPanelProps {
  requestId?: string | number;
  compact?: boolean;
  allowSelectClaim?: boolean;
  onSelectRequest?: (id: string | number) => void;
  title?: string;
}

export default function LiveAgentPanel({
  requestId,
  compact = false,
  allowSelectClaim = false,
  onSelectRequest,
  title,
}: LiveAgentPanelProps) {
  const navigate = useNavigate();
  const [selectedId, setSelectedId] = useState<string | number | undefined>(requestId);
  const [requestsList, setRequestsList] = useState<any[]>([]);
  const [request, setRequest] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [done, setDone] = useState(false);
  const [activeTab, setActiveTab] = useState('all');
  const [wsConnected, setWsConnected] = useState(false);
  const pillsRef = useRef<HTMLDivElement>(null);
  const userPinnedRef = useRef(false);
  const requestsListRef = useRef<any[]>([]);
  useEffect(() => { requestsListRef.current = requestsList; }, [requestsList]);

  // Synchronize internal selection with prop
  useEffect(() => {
    if (requestId !== undefined) {
      setSelectedId(requestId);
      userPinnedRef.current = true;
    }
  }, [requestId]);

  // Load claims list and optionally auto-select currently running claims
  const loadClaimsList = useCallback(async (autoSwitchActive = false) => {
    if (!allowSelectClaim && requestId) return [];
    try {
      const reqs = await api.listRequests();
      setRequestsList(reqs);

      // Prioritize active running claims (processing or pending)
      const runningClaim = reqs.find((r: any) => r.status === 'processing' || r.status === 'pending');
      const inReviewClaim = reqs.find((r: any) => r.status === 'human_review' || r.status === 'escalated');

      // Auto-switch to running claim if user hasn't explicitly pinned an old claim,
      // or if autoSwitchActive is true, or if no claim has been selected yet
      if (runningClaim && (autoSwitchActive || !userPinnedRef.current || !selectedId)) {
        if (selectedId !== runningClaim.id) {
          setSelectedId(runningClaim.id);
          setDone(false);
          if (onSelectRequest) onSelectRequest(runningClaim.id);
        }
      } else if (!selectedId && reqs.length > 0) {
        const chosen = runningClaim || inReviewClaim || reqs[0];
        setSelectedId(chosen.id);
        if (onSelectRequest) onSelectRequest(chosen.id);
      }
      return reqs;
    } catch (err) {
      console.error('Error fetching claims list:', err);
      return [];
    }
  }, [allowSelectClaim, requestId, selectedId, onSelectRequest]);

  // Initial load
  useEffect(() => {
    loadClaimsList(true);
  }, [allowSelectClaim, requestId]);

  const fetchRequest = useCallback(async () => {
    if (!selectedId) return;
    try {
      const data = await api.getRequest(selectedId);
      setRequest(data);
      if (['approved', 'rejected', 'denied', 'escalated'].includes(data.status)) {
        setDone(true);
      } else {
        setDone(false);
      }
    } catch {
      /* ignore */
    } finally {
      setLoading(false);
    }
  }, [selectedId]);

  useEffect(() => {
    if (selectedId) {
      setLoading(true);
      fetchRequest();
    }
  }, [selectedId, fetchRequest]);

  // WebSocket real-time updates for instant live streaming (event-driven, no listRequests storm)
  useEffect(() => {
    const token = typeof localStorage !== 'undefined' ? localStorage.getItem('token') : null;
    if (!token || typeof WebSocket === 'undefined') return;

    const wsBase = (import.meta.env.VITE_API_URL || 'http://localhost:8000')
      .replace('http://', 'ws://')
      .replace('https://', 'wss://');

    let socket: WebSocket | null = null;
    try {
      socket = new WebSocket(`${wsBase}/ws/agent-runs?token=${encodeURIComponent(token)}`);
      socket.onopen = () => setWsConnected(true);
      socket.onclose = () => setWsConnected(false);
      socket.onerror = () => setWsConnected(false);
      socket.onmessage = (ev) => {
        try {
          const data = JSON.parse(ev.data);
          if (data?.type === 'ping') return;
          if (data?.type === 'agent_update') {
            const evtReqId = data.request_id;
            const known = requestsListRef.current.some((r: any) => String(r.id) === String(evtReqId));
            if (!known || (!userPinnedRef.current && evtReqId && String(evtReqId) !== String(selectedId))) {
              loadClaimsList(!userPinnedRef.current);
            }
            if (selectedId && String(evtReqId) === String(selectedId)) {
              fetchRequest();
            }
            return;
          }
          if (data?.type === 'snapshot' && selectedId) {
            fetchRequest();
          }
        } catch {
          if (selectedId) fetchRequest();
        }
      };
    } catch {
      setWsConnected(false);
    }

    return () => {
      setWsConnected(false);
      if (socket) {
        try { socket.close(); } catch {}
      }
    };
  }, [loadClaimsList, fetchRequest, selectedId]);

  // Fallback polling only when WebSocket is disconnected and current claim is running
  useEffect(() => {
    if (!selectedId || done || wsConnected) return;
    const iv = setInterval(fetchRequest, 2500);
    return () => clearInterval(iv);
  }, [selectedId, done, wsConnected, fetchRequest]);

  // Fallback background check for new claims only when WebSocket is disconnected
  useEffect(() => {
    if (!allowSelectClaim || wsConnected) return;
    const iv = setInterval(() => {
      loadClaimsList(!userPinnedRef.current);
    }, 6000);
    return () => clearInterval(iv);
  }, [allowSelectClaim, wsConnected, loadClaimsList]);

  // Manual refresh both claims list and current request
  const handleManualRefresh = async () => {
    setRefreshing(true);
    try {
      await loadClaimsList(false);
      if (selectedId) {
        await fetchRequest();
      }
    } finally {
      setRefreshing(false);
    }
  };

  // Auto-focus active agent tab
  const activeAgentId = (request?.agent_runs || [])
    .filter((r: any) => r.status === 'active')
    .sort((a: any, b: any) => b.id - a.id)[0]?.agent_id;

  useEffect(() => {
    if (!activeAgentId || done) return;
    setActiveTab(activeAgentId);
    const pill = pillsRef.current?.querySelector(`[data-agent="${activeAgentId}"]`);
    pill?.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
  }, [activeAgentId, done]);

  const getRun = (agentId: string) =>
    (request?.agent_runs || [])
      .filter((r: any) => r.agent_id === agentId)
      .sort((a: any, b: any) => b.id - a.id)[0];

  // Flatten & sort logs
  const allLogs = (request?.agent_runs || [])
    .flatMap((r: any) => (r.details?.logs || []).map((l: any) => ({ ...l, agent: r.agent_id })))
    .sort((a: any, b: any) => (a.t || '').localeCompare(b.t || ''));

  const counts: Record<string, number> = {};
  allLogs.forEach((l) => {
    counts[l.agent] = (counts[l.agent] || 0) + 1;
  });

  const filteredLogs = activeTab === 'all' ? allLogs : allLogs.filter((l) => l.agent === activeTab);

  const completedCount = request?.agent_runs?.filter((r: any) => r.status === 'completed').length || 0;
  const progress = Math.min(100, Math.round((completedCount / 7) * 100));

  const handleClaimChange = (id: string | number) => {
    userPinnedRef.current = true;
    setSelectedId(id);
    if (onSelectRequest) onSelectRequest(id);
  };

  // Check if there is an active running claim that is NOT currently selected
  const runningClaim = requestsList.find((r: any) => r.status === 'processing' || r.status === 'pending');
  const isViewingRunning = runningClaim && runningClaim.id === selectedId;

  return (
    <div className="bg-card rounded-2xl border border-border shadow-card overflow-hidden transition-all">
      {/* ── Top Header Bar ── */}
      <div className="p-5 border-b border-border flex items-center justify-between flex-wrap gap-4 bg-muted/20">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-secondary/10 flex items-center justify-center border border-secondary/20">
            <Activity className={`w-5 h-5 text-secondary ${!done ? 'animate-pulse' : ''}`} />
          </div>
          <div>
            <div className="flex items-center gap-2 flex-wrap">
              <h3 className="font-bold text-foreground text-base flex items-center gap-2">
                {title || 'Live AI Agent Pipeline & Terminal'}
              </h3>
              {request && (
                <span className="font-mono text-xs px-2 py-0.5 rounded-md bg-secondary/10 text-secondary border border-secondary/20 font-semibold">
                  {request.request_code}
                </span>
              )}
              {request && (
                <span
                  className={`text-[11px] font-bold px-2 py-0.5 rounded-full flex items-center gap-1 ${
                    request.status === 'approved'
                      ? 'bg-emerald-500/10 text-emerald-600 border border-emerald-500/20'
                      : request.status === 'rejected' || request.status === 'denied'
                      ? 'bg-destructive/10 text-destructive border border-destructive/20'
                      : request.status === 'processing' || request.status === 'pending'
                      ? 'bg-secondary/10 text-secondary border border-secondary/20 animate-pulse'
                      : 'bg-amber-500/10 text-amber-600 border border-amber-500/20'
                  }`}
                >
                  {(request.status === 'processing' || request.status === 'pending') && (
                    <span className="w-1.5 h-1.5 rounded-full bg-secondary animate-ping mr-0.5" />
                  )}
                  {request.status?.toUpperCase().replace('_', ' ')}
                </span>
              )}
              {request && (request.status === 'processing' || request.status === 'pending') && (
                <span className="text-[10px] font-semibold text-secondary bg-secondary/15 px-2 py-0.5 rounded-full border border-secondary/30 hidden sm:inline-flex items-center gap-1">
                  <span className="w-1.5 h-1.5 rounded-full bg-secondary animate-pulse" /> Live Execution Stream
                </span>
              )}
            </div>
            {request && (
              <p className="text-muted-foreground text-xs mt-0.5">
                {request.patient_name} · {request.procedure_name} · Provider: {request.insurance_provider}
              </p>
            )}
          </div>
        </div>

        {/* Claim Selector & Action Controls */}
        <div className="flex items-center gap-2 flex-wrap">
          {runningClaim && !isViewingRunning && (
            <button
              onClick={() => {
                userPinnedRef.current = false;
                setSelectedId(runningClaim.id);
                setDone(false);
                if (onSelectRequest) onSelectRequest(runningClaim.id);
              }}
              className="flex items-center gap-1.5 text-xs font-semibold px-2.5 py-1.5 rounded-lg bg-secondary/15 text-secondary border border-secondary/30 hover:bg-secondary/25 transition-all animate-pulse"
              title="Click to watch currently running PA agent logs"
            >
              <Activity className="w-3.5 h-3.5 animate-spin" />
              <span>Watch Live ({runningClaim.request_code})</span>
            </button>
          )}

          {allowSelectClaim && requestsList.length > 0 && (
            <div className="flex items-center gap-2">
              <span className="text-xs text-muted-foreground font-medium hidden sm:inline">Select Claim:</span>
              <select
                value={selectedId || ''}
                onChange={(e) => handleClaimChange(e.target.value)}
                className="rounded-lg border border-border bg-background px-2.5 py-1.5 text-xs font-mono font-medium focus:outline-none focus:ring-2 focus:ring-secondary/30"
              >
                {requestsList.map((r: any) => (
                  <option key={r.id} value={r.id}>
                    {r.request_code} — {r.patient_name} [{r.status.toUpperCase()}]
                  </option>
                ))}
              </select>
            </div>
          )}

          <Button
            variant="outline"
            size="sm"
            onClick={handleManualRefresh}
            disabled={loading || refreshing}
            className="h-8 gap-1 text-xs"
          >
            <RotateCcw className={`w-3.5 h-3.5 ${refreshing || loading ? 'animate-spin' : ''}`} /> Refresh
          </Button>

          {request && (
            <Link to={`/result/${request.id}`}>
              <Button size="sm" variant="ghost" className="h-8 gap-1 text-xs text-secondary hover:text-secondary hover:bg-secondary/10">
                Full Report <ExternalLink className="w-3.5 h-3.5" />
              </Button>
            </Link>
          )}
        </div>
      </div>

      {loading && !request ? (
        <div className="flex items-center justify-center h-52">
          <Loader2 className="w-8 h-8 animate-spin text-secondary" />
        </div>
      ) : !request ? (
        <div className="p-12 text-center text-muted-foreground text-sm">
          No prior authorization claim selected.
        </div>
      ) : (
        <div className="p-5 space-y-4">
          {/* ── 7-Agent Execution Pills ── */}
          <div>
            <div className="flex items-center justify-between mb-2">
              <span className="text-xs font-semibold text-muted-foreground uppercase tracking-wider">
                Multi-Agent Execution Pipeline (7 Agents)
              </span>
              <span className="text-xs font-mono text-muted-foreground">
                Progress: <strong className="text-foreground">{progress}%</strong> ({completedCount}/7 agents finished)
              </span>
            </div>
            <div ref={pillsRef} className="flex gap-2 overflow-x-auto pb-1 scrollbar-hide">
              {AGENTS.map((a) => (
                <AgentPill key={a.id} agent={a} run={getRun(a.id)} />
              ))}
            </div>
          </div>

          {/* ── Progress Bar ── */}
          <div className="flex items-center gap-3">
            <div className="flex-1 h-2 bg-muted rounded-full overflow-hidden">
              <motion.div
                className="h-full rounded-full"
                animate={{ width: `${progress}%` }}
                transition={{ duration: 0.6 }}
                style={{
                  background: done
                    ? 'hsl(var(--success))'
                    : 'linear-gradient(90deg, hsl(var(--secondary)), hsl(200, 95%, 55%))',
                }}
              />
            </div>
            {!done && <Loader2 className="w-4 h-4 animate-spin text-secondary shrink-0" />}
          </div>

          {/* ── Log Console ── */}
          <div className="rounded-xl border border-border overflow-hidden">
            <div className="px-4 py-2.5 bg-muted/40 border-b border-border flex items-center justify-between flex-wrap gap-2">
              <div className="flex items-center gap-2">
                <Terminal className="w-4 h-4 text-secondary" />
                <span className="text-xs font-bold text-foreground font-mono">
                  &gt;_ Real-Time Agent Trace Logs ({allLogs.length})
                </span>
              </div>
              <LogTabs active={activeTab} counts={counts} onChange={setActiveTab} />
            </div>
            <div className="p-2 bg-zinc-950">
              <LogStream logs={filteredLogs} heightCls={compact ? 'h-[280px]' : 'h-[380px]'} />
            </div>
          </div>

          {/* ── Decision Banner if completed ── */}
          {done && (
            <div
              className={`p-4 rounded-xl border flex items-center justify-between flex-wrap gap-3 ${
                request.status === 'approved'
                  ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-800 dark:text-emerald-300'
                  : request.status === 'rejected' || request.status === 'denied'
                  ? 'bg-destructive/10 border-destructive/30 text-destructive'
                  : 'bg-amber-500/10 border-amber-500/30 text-amber-800 dark:text-amber-300'
              }`}
            >
              <div className="flex items-center gap-3">
                {request.status === 'approved' ? (
                  <CheckCircle2 className="w-5 h-5 text-emerald-500 shrink-0" />
                ) : request.status === 'rejected' || request.status === 'denied' ? (
                  <XCircle className="w-5 h-5 text-destructive shrink-0" />
                ) : (
                  <AlertTriangle className="w-5 h-5 text-amber-500 shrink-0" />
                )}
                <div>
                  <h4 className="font-bold text-sm">
                    Automated Pipeline Complete — Decision: {request.decision?.toUpperCase() || request.status.toUpperCase()}
                  </h4>
                  <p className="text-xs opacity-90 mt-0.5">
                    {request.confidence_score
                      ? `Confidence: ${Math.round(request.confidence_score * 100)}% · `
                      : ''}
                    {request.risk_score ? `Risk Score: ${Math.round(request.risk_score)} · ` : ''}
                    Processed {completedCount} agent operations.
                  </p>
                </div>
              </div>
              <Link to={`/result/${request.id}`}>
                <Button size="sm" className="gradient-accent text-secondary-foreground border-0 gap-1.5 text-xs">
                  Review Adjudication & Evidence <ArrowRight className="w-3.5 h-3.5" />
                </Button>
              </Link>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
