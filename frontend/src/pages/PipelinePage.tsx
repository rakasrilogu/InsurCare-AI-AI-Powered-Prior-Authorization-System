import { useParams, Link } from 'react-router-dom';
import { ArrowLeft } from 'lucide-react';
import DashboardLayout from '@/components/DashboardLayout';
import LiveAgentPanel from '@/components/LiveAgentPanel';

export default function PipelinePage() {
  const { id } = useParams<{ id: string }>();

  return (
    <DashboardLayout>
      <div className="space-y-6 animate-slide-up pb-10">
        <div className="flex items-center justify-between">
          <Link
            to="/dashboard"
            className="inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-foreground transition-colors"
          >
            <ArrowLeft className="w-4 h-4" /> Back to Dashboard
          </Link>
          <span className="text-xs font-semibold px-3 py-1 rounded-full bg-purple-500/10 text-purple-600 border border-purple-500/20">
            Insurer AI Execution Monitor
          </span>
        </div>

        <LiveAgentPanel requestId={id} allowSelectClaim={!id} />
      </div>
    </DashboardLayout>
  );
}
