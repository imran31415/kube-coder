import { useCallback, useEffect, useRef, useState } from 'preact/hooks';

/**
 * Load something once when a component appears.
 *
 * Gives back the answer, or the failure in the caller's own shape, and a
 * `retry` that asks again with `fresh` set. An answer that arrives after the
 * component is gone, or after a newer load began, is dropped.
 */
export function useLoad<T, E>(
  load: (fresh: boolean) => Promise<T>,
  toError: (e: unknown) => E,
): { data: T | null; error: E | null; retry: () => void } {
  const [state, setState] = useState<{ data: T | null; error: E | null }>({
    data: null,
    error: null,
  });
  const latest = useRef(0);
  const fns = useRef({ load, toError });
  fns.current = { load, toError };

  const run = useCallback((fresh: boolean) => {
    const mine = ++latest.current;
    setState({ data: null, error: null });
    fns.current.load(fresh).then(
      (data) => {
        if (mine === latest.current) setState({ data, error: null });
      },
      (e) => {
        if (mine === latest.current) setState({ data: null, error: fns.current.toError(e) });
      },
    );
  }, []);

  useEffect(() => {
    run(false);
    return () => {
      latest.current++;
    };
  }, [run]);

  return { ...state, retry: () => run(true) };
}
