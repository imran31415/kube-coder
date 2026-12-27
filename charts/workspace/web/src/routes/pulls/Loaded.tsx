import type { ComponentChildren } from 'preact';
import { pullErrorFrom, type PullError } from '../../api/pulls';
import { PullErrorLine } from '../../components/PrStatus';
import { CardListSkeleton } from '../../components/primitives/Skeleton';
import { useLoad } from '../../hooks/useLoad';

/**
 * One part of a pull request that is read when its tab opens.
 *
 * Owns the three states every such part has, so each tab only writes what it
 * shows: a placeholder while loading, one short line with Retry when it
 * cannot be read, and "Not updated." above an old answer.
 */
export function Loaded<T extends { stale?: boolean; error?: PullError | null }>({
  load,
  what,
  children,
}: {
  load: (fresh: boolean) => Promise<T>;
  /** Named in the placeholder and the error line: "the changed files". */
  what: string;
  children: (data: T) => ComponentChildren;
}) {
  const { data, error, retry } = useLoad(load, (e) => pullErrorFrom(e, what));
  if (error) return <PullErrorLine error={error} onRetry={retry} />;
  if (!data) return <CardListSkeleton count={2} compact label={`Loading ${what}`} />;
  return (
    <>
      {data.error && (
        <PullErrorLine
          error={data.error}
          onRetry={retry}
          prefix={data.stale ? 'Not updated.' : undefined}
        />
      )}
      {children(data)}
    </>
  );
}
