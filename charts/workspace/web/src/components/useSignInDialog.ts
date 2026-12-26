import { useEffect, useState } from 'preact/hooks';
import type { ProviderSignInDialogType } from './ProviderSignInDialog';

/** The sign-in dialog component once `wanted` first turns true, else null.
 *  Fetches its module on demand so the pages that carry a sign-in card or
 *  badge do not pay for the three setup flows up front (#1142). */
export function useSignInDialog(wanted: boolean): ProviderSignInDialogType | null {
  const [Dialog, setDialog] = useState<ProviderSignInDialogType | null>(null);
  useEffect(() => {
    if (!wanted || Dialog) return;
    let alive = true;
    void import('./ProviderSignInDialog').then((m) => {
      if (alive) setDialog(() => m.ProviderSignInDialog);
    });
    return () => { alive = false; };
  }, [wanted, Dialog]);
  return Dialog;
}
