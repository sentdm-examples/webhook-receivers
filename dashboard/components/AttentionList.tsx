'use client';

import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { canMarkHandled, formatCount, formatTime, outboxLine } from '@/lib/format';
import { fetchReceiver, useLive } from '@/lib/live';
import { type Attention, type AttentionItem, type Initial, LIST_LIMIT, MESSAGE_ID_PATTERN, type Problem as ProblemInfo } from '@/lib/types';
import { LiveToggle } from './LiveToggle';
import { Pill, StatusPill } from './Pill';
import { Empty, Problem } from './Problem';
import { RollButton } from './Roll';

const ITEM_NOUN = (total: number) => `${formatCount(total)} ${total === 1 ? 'item needs' : 'items need'} attention`;

export function AttentionList({ initial }: { initial: Initial<Attention> }) {
  const [paused, setPaused] = useState(false);
  const { data, problem } = useLive<Attention>(`attention?limit=${LIST_LIMIT}`, initial, paused);
  const [handled, setHandled] = useState<ReadonlySet<string>>(new Set());
  const [working, setWorking] = useState<string | null>(null);
  const [failure, setFailure] = useState<ProblemInfo | null>(null);
  const [announcement, setAnnouncement] = useState('');
  const heading = useRef<HTMLHeadingElement>(null);

  // Forget a handled id once the receiver stops listing it, so a newer failure of the same message shows up again.
  useEffect(() => {
    if (!data) return;
    const listed = new Set(data.items.map((item) => item.id));
    setHandled((previous) => {
      const next = new Set([...previous].filter((id) => listed.has(id)));
      return next.size === previous.size ? previous : next;
    });
  }, [data]);

  async function markHandled(item: AttentionItem) {
    if (!canMarkHandled(item.id)) {
      setFailure({ code: 'unsupported_id', message: 'The dashboard does not accept this item id, so the item was not marked as handled. Mark it handled through the receiver API instead.' });
      return;
    }
    setWorking(item.id);
    setFailure(null);
    const result = await fetchReceiver<{ id: string }>(`attention/${encodeURIComponent(item.id)}/resolve`, 'POST');
    setWorking(null);
    // A 404 means the receiver no longer lists the item, which is the state the person asked for.
    if (!result.ok && result.problem.code !== 'not_found') {
      setFailure(result.problem);
      return;
    }
    setHandled((previous) => new Set(previous).add(item.id));
    setAnnouncement(`Marked ${item.kind === 'reply' ? 'the reply' : 'the message'} as handled.`);
    heading.current?.focus();
  }

  const items = data?.items.filter((item) => !handled.has(item.id));
  const hiddenCount = data && items ? data.items.length - items.length : 0;
  const total = data ? Math.max(data.total - hiddenCount, items?.length ?? 0) : 0;

  return (
    <section className="band pad">
      <div className="section-title">
        <h2 ref={heading} tabIndex={-1}>
          {data ? ITEM_NOUN(total) : 'Items'}
        </h2>
        <LiveToggle paused={paused} onToggle={() => setPaused((value) => !value)} />
      </div>
      <p className="muted outbox-line">{data ? outboxLine(data.outbox) : 'The alert status is not known yet.'}</p>
      <p className="sr-only" role="status">
        {announcement}
      </p>
      {problem && <Problem problem={problem} />}
      {failure && <Problem problem={failure} />}
      {items && items.length > 0 && (
        <>
          <div className="table-wrap">
            <table className="table stack">
              <caption className="sr-only">Messages that did not go out and replies that need an answer, newest first. Times are Eastern Time.</caption>
              <thead>
                <tr>
                  <th scope="col">Item</th>
                  <th scope="col">Type</th>
                  <th scope="col">Detail</th>
                  <th scope="col">Phone</th>
                  <th scope="col">Time (ET)</th>
                  <th scope="col">Action</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id}>
                    <td className="lead">
                      {item.kind === 'message' && item.messageId && MESSAGE_ID_PATTERN.test(item.messageId) ? (
                        <Link href={`/messages/${item.messageId}`} className="mono-text id-link">
                          {item.messageId}
                        </Link>
                      ) : (
                        <span className="mono-text id-link">{item.messageId ?? item.id}</span>
                      )}
                      {item.channel && <span className="sub">{item.channel}</span>}
                    </td>
                    <td data-label="Type">{item.kind === 'message' && item.status ? <StatusPill status={item.status} /> : <Pill text="Reply" tone="warn" />}</td>
                    <td data-label="Detail" className="wide text-cell">
                      {item.kind === 'reply' ? (
                        item.text ? (
                          <q>{item.text}</q>
                        ) : (
                          <span className="faint">No text</span>
                        )
                      ) : item.reasonCode || item.reason ? (
                        <>
                          {item.reasonCode && <span className="mono-text">{item.reasonCode}</span>}
                          {item.reason && <span className="sub">{item.reason}</span>}
                        </>
                      ) : (
                        <span className="faint">No reason given</span>
                      )}
                    </td>
                    <td data-label="Phone">{item.phone ? <span className="mono-text">{item.phone}</span> : <span className="faint">Not known</span>}</td>
                    <td className="when" data-label="Time">
                      {formatTime(item.at)}
                    </td>
                    <td className="wide">
                      <RollButton
                        className="btn-ghost btn-sm"
                        text="Mark handled"
                        disabled={working !== null}
                        aria-label={`Mark ${item.kind === 'reply' ? 'reply' : 'message'} ${item.messageId ?? item.id} handled`}
                        onClick={() => void markHandled(item)}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {total > items.length && <p className="muted more">{`Showing the newest ${formatCount(items.length)} of ${formatCount(total)}.`}</p>}
        </>
      )}
      {items?.length === 0 && <Empty title="Nothing needs attention">Every failed message and every customer reply has been handled.</Empty>}
      {!items && !problem && <Empty title="Loading items">Fetching the open items from the receiver.</Empty>}
    </section>
  );
}
