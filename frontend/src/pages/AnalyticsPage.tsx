import { useEffect, useState } from 'react';
import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer, CartesianGrid, LineChart, Line, PieChart, Pie, Cell } from 'recharts';
import DashboardLayout from '@/components/DashboardLayout';
import StatCard from '@/components/StatCard';
import { Clock, TrendingDown, TrendingUp, DollarSign, Loader2 } from 'lucide-react';
import { api } from '@/lib/api';
import { useAuth } from '@/contexts/AuthContext';

const PIE_COLORS = [
  'hsl(217,91%,53%)',
  'hsl(142,71%,45%)',
  'hsl(38,92%,50%)',
  'hsl(280,67%,50%)',
  'hsl(0,72%,51%)',
];

export default function AnalyticsPage() {
  const { isInsurer } = useAuth();
  const [analytics, setAnalytics] = useState<any>(null);
  const [weeklyData, setWeeklyData] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    Promise.all([api.analytics(), api.analyticsWeekly()])
      .then(([summary, weekly]) => {
        setAnalytics(summary);
        setWeeklyData(weekly);
      })
      .catch(console.error)
      .finally(() => setLoading(false));
  }, []);

  const total = analytics?.total_requests ?? 0;
  const liveApprovalRate = analytics?.approval_rate ?? 0;
  const liveDenialRate = analytics?.denial_rate ?? 0;
  const avgProcSec = analytics?.avg_processing_seconds ?? 0;
  const processingTrend = analytics?.processing_time_trend ?? [];
  const insurerDist = (analytics?.insurer_distribution ?? []).map((item: any, idx: number) => ({
    ...item,
    color: PIE_COLORS[idx % PIE_COLORS.length],
  }));

  const metrics = isInsurer
    ? [
        { label: 'Approval Rate', value: liveApprovalRate },
        { label: 'Auto-Decision Rate', value: analytics?.auto_decision_rate ?? 0 },
        { label: 'Document Completeness', value: analytics?.document_completeness_rate ?? 0 },
        { label: 'SLA Compliance (<120s)', value: analytics?.sla_compliance_rate ?? 0 },
      ]
    : [
        { label: 'Approval Rate', value: liveApprovalRate },
        { label: 'Document Completeness', value: analytics?.document_completeness_rate ?? 0 },
        { label: 'SLA Compliance (<120s)', value: analytics?.sla_compliance_rate ?? 0 },
      ];

  return (
    <DashboardLayout>
      <div className="space-y-8 animate-slide-up">
        <div>
          <h1 className="text-2xl font-bold text-foreground">Analytics</h1>
          <p className="text-muted-foreground text-sm">
            {isInsurer
              ? 'Live insurer claim adjudication metrics calculated from database records.'
              : 'Live prior authorization turnaround and approval metrics for your hospital.'}
          </p>
        </div>

        {loading ? (
          <div className="flex items-center justify-center h-40"><Loader2 className="w-7 h-7 animate-spin text-secondary" /></div>
        ) : (
          <>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-6">
              <StatCard
                title="Avg Processing Time"
                value={avgProcSec > 0 ? `${avgProcSec}s` : '—'}
                subtitle="From live pipeline runs"
                icon={Clock}
                variant="accent"
              />
              <StatCard title="Live Approval Rate" value={`${liveApprovalRate}%`} icon={TrendingUp} />
              <StatCard title="Live Denial Rate" value={`${liveDenialRate}%`} icon={TrendingDown} />
              <StatCard title="Total Processed" value={total} subtitle="From database records" icon={DollarSign} variant="success" />
            </div>

            <div className="grid lg:grid-cols-2 gap-6">
              <div className="bg-card rounded-2xl p-6 shadow-card">
                <h3 className="font-semibold text-foreground mb-4">Weekly Decisions</h3>
                {weeklyData.every(d => d.approved === 0 && d.denied === 0 && d.review === 0) ? (
                  <div className="flex items-center justify-center h-[280px] text-sm text-muted-foreground">No claims in the last 7 days.</div>
                ) : (
                  <ResponsiveContainer width="100%" height={280}>
                    <BarChart data={weeklyData} barGap={2}>
                      <CartesianGrid strokeDasharray="3 3" stroke="hsl(220, 13%, 91%)" />
                      <XAxis dataKey="day" tick={{ fontSize: 12, fill: 'hsl(220, 10%, 46%)' }} />
                      <YAxis allowDecimals={false} tick={{ fontSize: 12, fill: 'hsl(220, 10%, 46%)' }} />
                      <Tooltip contentStyle={{ borderRadius: '12px', border: 'none', boxShadow: '0 10px 25px -5px rgb(0 0 0 / 0.1)' }} />
                      <Bar dataKey="approved" fill="hsl(142, 71%, 45%)" radius={[4,4,0,0]} name="Approved" />
                      <Bar dataKey="denied"   fill="hsl(0, 72%, 51%)"   radius={[4,4,0,0]} name="Denied" />
                      <Bar dataKey="review"   fill="hsl(38, 92%, 50%)"  radius={[4,4,0,0]} name="In Review" />
                    </BarChart>
                  </ResponsiveContainer>
                )}
              </div>

              <div className="bg-card rounded-2xl p-6 shadow-card">
                <h3 className="font-semibold text-foreground mb-4">Processing Time Trend (Seconds)</h3>
                {processingTrend.every((p: any) => p.seconds === 0) ? (
                  <div className="flex items-center justify-center h-[280px] text-sm text-muted-foreground">No completed pipeline timings yet.</div>
                ) : (
                  <ResponsiveContainer width="100%" height={280}>
                    <LineChart data={processingTrend}>
                      <CartesianGrid strokeDasharray="3 3" stroke="hsl(220, 13%, 91%)" />
                      <XAxis dataKey="day" tick={{ fontSize: 12, fill: 'hsl(220, 10%, 46%)' }} />
                      <YAxis tick={{ fontSize: 12, fill: 'hsl(220, 10%, 46%)' }} />
                      <Tooltip contentStyle={{ borderRadius: '12px', border: 'none', boxShadow: '0 10px 25px -5px rgb(0 0 0 / 0.1)' }} />
                      <Line type="monotone" dataKey="seconds" stroke="hsl(217, 91%, 53%)" strokeWidth={3}
                        dot={{ fill: 'hsl(217, 91%, 53%)', r: 5 }} name="Avg Time (sec)" />
                    </LineChart>
                  </ResponsiveContainer>
                )}
              </div>

              <div className="bg-card rounded-2xl p-6 shadow-card">
                <h3 className="font-semibold text-foreground mb-4">Requests by Insurer</h3>
                {insurerDist.length === 0 ? (
                  <div className="flex items-center justify-center h-[220px] text-sm text-muted-foreground">No claims recorded yet.</div>
                ) : (
                  <div className="flex items-center gap-6">
                    <ResponsiveContainer width="50%" height={220}>
                      <PieChart>
                        <Pie data={insurerDist} cx="50%" cy="50%" innerRadius={55} outerRadius={90} paddingAngle={2} dataKey="value">
                          {insurerDist.map((e: any, i: number) => <Cell key={i} fill={e.color} />)}
                        </Pie>
                        <Tooltip contentStyle={{ borderRadius: '12px', border: 'none' }} />
                      </PieChart>
                    </ResponsiveContainer>
                    <div className="space-y-3 flex-1">
                      {insurerDist.map((e: any, i: number) => (
                        <div key={i} className="flex items-center gap-3">
                          <div className="w-3 h-3 rounded-full shrink-0" style={{ backgroundColor: e.color }} />
                          <span className="text-sm text-foreground">{e.name}</span>
                          <span className="text-sm font-medium text-muted-foreground ml-auto">{e.value}% ({e.count})</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              <div className="bg-card rounded-2xl p-6 shadow-card">
                <h3 className="font-semibold text-foreground mb-6">
                  {isInsurer ? 'AI Performance Metrics' : 'Turnaround & Completeness Metrics'}
                </h3>
                <div className="space-y-5">
                  {metrics.map(m => (
                    <div key={m.label}>
                      <div className="flex justify-between mb-1.5">
                        <span className="text-sm font-medium text-foreground">{m.label}</span>
                        <span className="text-sm font-bold text-foreground">{m.value}%</span>
                      </div>
                      <div className="h-2 bg-muted rounded-full overflow-hidden">
                        <div className="h-full bg-secondary rounded-full transition-all duration-700" style={{ width: `${m.value}%` }} />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>

            <div className="bg-card rounded-2xl p-6 shadow-card">
              <h3 className="font-semibold text-foreground mb-4">Live Status Breakdown</h3>
              {Object.keys(analytics?.by_status || {}).length === 0 ? (
                <p className="text-sm text-muted-foreground">No claim records in database.</p>
              ) : (
                <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                  {Object.entries(analytics.by_status).map(([status, count]: [string, any]) => (
                    <div key={status} className="text-center p-4 rounded-xl bg-muted/30">
                      <p className="text-2xl font-bold text-foreground">{count}</p>
                      <p className="text-xs text-muted-foreground capitalize mt-1">{status.replace(/_/g, ' ')}</p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </DashboardLayout>
  );
}
