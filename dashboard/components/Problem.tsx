import type { Problem as ProblemInfo } from '@/lib/types';

const TITLES: Record<string, string> = {
  receiver_unreachable: 'The receiver is not reachable',
  receiver_unauthorized: 'The receiver rejected the admin token',
  receiver_admin_disabled: 'The receiver has its data API turned off',
  receiver_invalid_response: 'That does not look like a webhook receiver',
  unsupported_id: 'This item cannot be marked handled here',
  dashboard_unreachable: 'The dashboard lost its connection',
};

export function Problem({ problem }: { problem: ProblemInfo }) {
  return (
    <div className="notice" role="alert">
      <strong>{TITLES[problem.code] ?? 'The receiver data could not be loaded'}</strong>
      <span>{problem.message}</span>
    </div>
  );
}

export function Empty({ title, children }: { title: string; children: string }) {
  return (
    <div className="empty">
      <strong>{title}</strong>
      <span>{children}</span>
    </div>
  );
}
