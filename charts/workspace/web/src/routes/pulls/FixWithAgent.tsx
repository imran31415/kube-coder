import { useState } from 'preact/hooks';
import { ApiError } from '../../api/client';
import { getFixPlan, pullErrorFrom, type FixPlan, type PullError } from '../../api/pulls';
import { AppLink } from '../../components/AppLink';
import { PromptDialog } from '../../components/ConfirmDialog';
import { MutatorOnly } from '../../components/MutatorOnly';
import { PullErrorLine } from '../../components/PrStatus';
import { Button } from '../../components/primitives/Button';
import { FIX_TARGET_NAME, sendFix, type FixSent } from './fix';

type Step =
  | { at: 'idle' }
  | { at: 'preparing' }
  /** The message is on screen for the user to read and edit. */
  | { at: 'editing'; plan: FixPlan }
  | { at: 'sending' }
  | { at: 'sent'; sent: FixSent }
  /** `reason`: it cannot be fixed from here. `error`: something failed, and
   *  `draft` is what the user had written when it did. */
  | { at: 'stopped'; reason?: string; error?: PullError; draft?: string };

/** A failed send in one short line. The target's own route has longer words
 *  for it; what the user needs is whether trying again can help. */
function sendErrorFrom(e: unknown): PullError {
  const status = e instanceof ApiError ? e.status : 0;
  const message =
    status === 429
      ? 'Too many Builds are running. Try again when one finishes.'
      : status === 409
        ? 'It is busy right now. Try again in a moment.'
        : 'Could not send it.';
  return { code: 'send_failed', message, action: 'retry' };
}

/**
 * Fix with agent: hand a pull request's failing checks to the agent that
 * wrote it. One button, then the message the agent will get, which the user
 * can edit, then one line saying where it went.
 */
export function FixWithAgent({ repo, number }: { repo: string; number: number }) {
  const [step, setStep] = useState<Step>({ at: 'idle' });

  /** Ask where the fix can go. `draft` is a message the user already wrote:
   *  after a failed send the target is asked for again, since it may have
   *  changed, but their words are kept. */
  const prepare = async (draft?: string) => {
    setStep({ at: 'preparing' });
    try {
      const plan = await getFixPlan(repo, number);
      setStep(
        plan.target
          ? { at: 'editing', plan: { ...plan, message: draft ?? plan.message } }
          : { at: 'stopped', reason: plan.reason },
      );
    } catch (e) {
      setStep({ at: 'stopped', draft, error: pullErrorFrom(e, 'the fix') });
    }
  };

  const send = async (plan: FixPlan, message: string) => {
    if (!plan.target) return;
    setStep({ at: 'sending' });
    try {
      setStep({ at: 'sent', sent: await sendFix(repo, number, plan.target, message) });
    } catch (e) {
      setStep({ at: 'stopped', draft: message, error: sendErrorFrom(e) });
    }
  };

  if (step.at === 'sent') {
    return (
      <p class="pulls-fix muted" role="status">
        {step.sent.text} <AppLink path={step.sent.path}>{step.sent.link}</AppLink>
      </p>
    );
  }

  const busy = step.at === 'preparing' || step.at === 'sending';
  const draft = step.at === 'stopped' ? step.draft : undefined;
  return (
    <MutatorOnly>
      <div class="pulls-fix">
        <Button variant="primary" disabled={busy} onClick={() => void prepare()}>
          {step.at === 'preparing' ? 'Preparing…' : step.at === 'sending' ? 'Sending…' : 'Fix with agent'}
        </Button>
        {step.at === 'stopped' && step.reason && (
          <span class="muted" role="status">
            {step.reason}
          </span>
        )}
        {step.at === 'stopped' && step.error && (
          <PullErrorLine error={step.error} onRetry={() => void prepare(draft)} />
        )}
      </div>
      <PromptDialog
        open={step.at === 'editing'}
        title="Fix with agent"
        body={
          step.at === 'editing' && step.plan.target
            ? `This goes to ${FIX_TARGET_NAME[step.plan.target.kind]}. You can edit it first.`
            : undefined
        }
        initial={step.at === 'editing' ? step.plan.message : ''}
        confirmLabel="Send"
        multiline
        onConfirm={(value) => {
          if (step.at === 'editing') void send(step.plan, value);
        }}
        onCancel={() => setStep({ at: 'idle' })}
      />
    </MutatorOnly>
  );
}
