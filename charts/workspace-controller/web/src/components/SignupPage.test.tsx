import { act, render, screen, fireEvent, waitFor, cleanup } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SignupPage } from './SignupPage';
import { signupRequest, SignupFailure, type SignupMe } from '../api/signup';

vi.mock('../api/signup', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/signup')>();
  return { ...actual, signupRequest: vi.fn() };
});
const request = vi.mocked(signupRequest);
const me: SignupMe = { login: 'octocat', eligible: true, csrfToken: 'csrf', operation: null,
  access: { state: 'allowed' }, typicalSeconds: null, supportUrl: '' };
const op = { operationId: 'op', slug: 'octocat', stage: 'identity', updatedAt: Date.now() / 1000, url: null, error: null };
const denied = (state: SignupMe['access']['state'], extra: Partial<SignupMe> = {}): SignupMe =>
  ({ ...me, eligible: false, access: { state }, ...extra });
const problem = (code: string, error: string, retryable: boolean, status: number) =>
  new SignupFailure({ code, error, retryable, error_id: 'ref123' }, status);
const calls = (path: string) => request.mock.calls.filter(call => call[0] === path).length;
let hidden = false;

beforeEach(() => {
  request.mockReset();
  hidden = false;
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('signup', () => {
  it('offers sign-in without calling admin APIs, with what they will need', async () => {
    request.mockRejectedValue(new SignupFailure({ code: 'unauthorized', error: 'Sign in.', retryable: false }, 401));
    render(<SignupPage />);
    expect(await screen.findByText('Continue with GitHub')).toHaveAttribute('href', '/oauth2/start?rd=%2Fsignup');
    expect(screen.getByText(/Claude Pro or Max plan/)).toBeInTheDocument();
    expect(request.mock.calls[0][0]).toBe('me');
  });

  it('submits once and shows real stages', async () => {
    request.mockResolvedValueOnce(me).mockResolvedValueOnce({ operation: op });
    render(<SignupPage />);
    fireEvent.click(await screen.findByText('Create workspace'));
    fireEvent.click(screen.getByText('Starting…'));
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Preparing sign-in'));
    expect(calls('workspace')).toBe(1);
  });

  it('resumes existing progress after refresh', async () => {
    request.mockResolvedValue({ ...me, operation: { ...op, stage: 'deployment' } });
    render(<SignupPage />);
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Starting workspace'));
    expect(screen.queryByText('Create workspace')).toBeNull();
  });

  it('offers a short failure reason and retry', async () => {
    request.mockResolvedValue({ ...me, operation: { ...op, stage: 'failed', error: { code: 'deploy_failed', error: 'Workspace deployment failed. Try again.', retryable: true, error_id: 'ref123' } } });
    render(<SignupPage />);
    expect(await screen.findByText('Retry setup')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Workspace deployment failed.');
    // A retryable fault needs no reference.
    expect(screen.queryByText(/ref123/)).toBeNull();
  });

  it('does not offer a retry for ownership conflicts, only a reference', async () => {
    request.mockResolvedValue({ ...me, operation: { ...op, stage: 'failed', error: { code: 'identity_conflict', error: 'Contact your administrator.', retryable: false, error_id: 'ref123' } } });
    render(<SignupPage />);
    await screen.findByText('Contact your administrator.');
    expect(screen.queryByText('Retry setup')).toBeNull();
    expect(screen.getByText('Ref ref123')).toBeInTheDocument();
    expect(screen.getByText('Copy reference')).toBeInTheDocument();
  });

  it('sends people to support instead when the operator gave a link', async () => {
    request.mockResolvedValue({ ...me, supportUrl: 'https://help.example.test', operation: { ...op, stage: 'failed', error: { code: 'identity_conflict', error: 'Contact your administrator.', retryable: false, error_id: 'ref123' } } });
    render(<SignupPage />);
    expect(await screen.findByText('Contact support')).toHaveAttribute('href', 'https://help.example.test');
    expect(screen.queryByText('Copy reference')).toBeNull();
  });

  it('shows an open action only when ready, and says so in the tab title', async () => {
    document.title = 'Kube Coder';
    request.mockResolvedValue({ ...me, operation: { ...op, stage: 'ready', url: 'https://octocat.example.test/' } });
    const { unmount } = render(<SignupPage />);
    expect(await screen.findByText('Open workspace →')).toHaveAttribute('href', 'https://octocat.example.test/');
    expect(screen.getByText(/Settings → Mobile app/)).toBeInTheDocument();
    await waitFor(() => expect(document.title).toBe('Your workspace is ready'));
    unmount();
    expect(document.title).toBe('Kube Coder');
  });

  it('checks status instead of replaying an ambiguous submission', async () => {
    request.mockResolvedValueOnce(me).mockRejectedValueOnce(new SignupFailure({ code: 'network_error', error: 'Connection lost.', retryable: true }));
    render(<SignupPage />);
    fireEvent.click(await screen.findByText('Create workspace'));
    await screen.findByText(/Checking whether setup started/);
    expect(screen.getByText('Create workspace')).toBeDisabled();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('a passing fault keeps the action button as the one way to try again', async () => {
    request.mockResolvedValueOnce(me).mockRejectedValueOnce(problem('busy', 'Workspace setup is busy. Try again shortly.', true, 429))
      .mockResolvedValueOnce({ operation: op });
    render(<SignupPage />);
    fireEvent.click(await screen.findByText('Create workspace'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Workspace setup is busy.');
    expect(screen.queryByText('Try again')).toBeNull();
    expect(screen.queryByText(/ref123/)).toBeNull();
    fireEvent.click(screen.getByText('Create workspace'));
    await waitFor(() => expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Preparing sign-in'));
    expect(calls('workspace')).toBe(2);
  });

  it('says when a page could not load, and Try again reloads it', async () => {
    request.mockRejectedValueOnce(problem('state_unavailable', 'Workspace progress is temporarily unavailable. Try again.', true, 503))
      .mockResolvedValueOnce(me);
    render(<SignupPage />);
    fireEvent.click(await screen.findByText('Try again'));
    expect(await screen.findByText('Create workspace')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('who gets in', () => {
  it('replaces the old dead end with a clear invite-only screen', async () => {
    request.mockResolvedValue(denied('closed'));
    render(<SignupPage />);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Signup is invite-only right now');
    expect(screen.queryByText('Create workspace')).toBeNull();
    expect(screen.queryByText(/administrator/)).toBeNull();
    // No support link configured: nothing to ask with.
    expect(screen.queryByText('Ask for access')).toBeNull();
    fireEvent.click(screen.getByText('Check again'));
    await waitFor(() => expect(calls('me')).toBe(2));
  });

  it('an invite-only visitor can ask for access when a support link is set', async () => {
    request.mockResolvedValue(denied('closed', { supportUrl: 'https://help.example/access' }));
    render(<SignupPage />);
    expect(await screen.findByText('Ask for access')).toHaveAttribute('href', 'https://help.example/access');
    expect(screen.getByText('Check again')).toBeInTheDocument();
  });

  it('joins the waitlist once, however often it is clicked', async () => {
    let answer: (value: unknown) => void = () => {};
    request.mockResolvedValueOnce(denied('joinable'))
      .mockImplementationOnce(() => new Promise(resolve => { answer = resolve; }));
    render(<SignupPage />);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('We’re at capacity');
    fireEvent.click(screen.getByText('Join the waitlist'));
    fireEvent.click(screen.getByText('Joining…'));
    expect(calls('waitlist')).toBe(1);
    expect(request.mock.calls[1]).toEqual(['waitlist', 'csrf']);
    await act(async () => answer({ access: { state: 'waitlisted', position: 3 } }));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('You’re #3 in line');
    expect(screen.getByText(/This page updates on its own/)).toBeInTheDocument();
    // Nothing is sent when a seat frees, so the page says to come back.
    expect(screen.getByText(/won’t message you .* come back here/)).toBeInTheDocument();
  });

  it('a join that finds a free seat goes straight to Create', async () => {
    request.mockResolvedValueOnce(denied('joinable')).mockResolvedValueOnce({ access: { state: 'allowed' } });
    render(<SignupPage />);
    fireEvent.click(await screen.findByText('Join the waitlist'));
    expect(await screen.findByText('Create workspace')).toBeEnabled();
  });

  it('while in line, re-checks about once a minute, only while the tab is visible', async () => {
    vi.useFakeTimers();
    request.mockResolvedValue(denied('waitlisted', { access: { state: 'waitlisted', position: 2 } }));
    render(<SignupPage />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(calls('me')).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(53000); });
    expect(calls('me')).toBe(1);   // never before 54 s (60 s − 10%)
    await act(async () => { await vi.advanceTimersByTimeAsync(14000); });
    expect(calls('me')).toBe(2);
    hidden = true;
    fireEvent(document, new Event('visibilitychange'));
    await act(async () => { await vi.advanceTimersByTimeAsync(300000); });
    expect(calls('me')).toBe(2);
    // Coming back checks at once.
    hidden = false;
    fireEvent(document, new Event('visibilitychange'));
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(calls('me')).toBe(3);
  });

  it('shows it is their turn when a seat frees up', async () => {
    request.mockResolvedValue({ ...me, access: { state: 'allowed', position: 1 } });
    render(<SignupPage />);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('It’s your turn');
    expect(screen.getByText('Create workspace')).toBeEnabled();
  });

  it('tells a new account the day it can sign up, with nothing to click', async () => {
    request.mockResolvedValue(denied('too_new', { access: { state: 'too_new', availableOn: '2027-01-12' } }));
    render(<SignupPage />);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Your GitHub account is too new');
    expect(screen.getByText(/You can sign up from .*2027/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Check again|Create workspace|Join/ })).toBeNull();
  });

  it('a blocked account sees one line, and support only when there is a link', async () => {
    request.mockResolvedValue(denied('blocked'));
    const { unmount } = render(<SignupPage />);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Signup isn’t available for this account');
    expect(screen.queryByText('Contact support')).toBeNull();
    unmount();
    request.mockResolvedValue(denied('blocked', { supportUrl: 'https://help.example.test' }));
    render(<SignupPage />);
    expect(await screen.findByText('Contact support')).toHaveAttribute('href', 'https://help.example.test');
  });

  it('a refused create re-reads the rules and shows why, not an error', async () => {
    request.mockResolvedValueOnce(me).mockRejectedValueOnce(problem('signup_full', 'No seats are free right now.', false, 409))
      .mockResolvedValueOnce(denied('joinable'));
    render(<SignupPage />);
    fireEvent.click(await screen.findByText('Create workspace'));
    expect(await screen.findByText('Join the waitlist')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('a seat from the line after a removed workspace says it is their turn, and recreates it', async () => {
    request.mockResolvedValueOnce({ ...me, access: { state: 'allowed', position: 1 }, operation: { ...op, stage: 'deleted' } })
      .mockResolvedValueOnce({ operation: op });
    render(<SignupPage />);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('It’s your turn');
    expect(screen.queryByText('Your workspace was removed')).toBeNull();
    fireEvent.click(screen.getByText('Create workspace'));
    await waitFor(() => expect(calls('retry')).toBe(1));
    expect(calls('workspace')).toBe(0);
  });

  it('an allowlisted person whose workspace was removed can simply recreate it', async () => {
    request.mockResolvedValue({ ...me, operation: { ...op, stage: 'deleted' } });
    render(<SignupPage />);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent('Your workspace was removed');
    expect(screen.getByText('Create workspace again')).toBeEnabled();
  });

  it('a removed workspace without a seat shows the way back in', async () => {
    request.mockResolvedValue(denied('joinable', { operation: { ...op, stage: 'deleted' } }));
    render(<SignupPage />);
    expect(await screen.findByText('Join the waitlist')).toBeInTheDocument();
    expect(screen.queryByText('Create workspace again')).toBeNull();
  });
});

describe('setup progress', () => {
  const at = (minutesAgo: number) => ({ ...op, stage: 'deployment', startedAt: Date.now() / 1000 - minutesAgo * 60 });

  it('says how long it usually takes', async () => {
    request.mockResolvedValue({ ...me, typicalSeconds: 360, operation: at(2) });
    render(<SignupPage />);
    expect(await screen.findByText('Started 2 min ago · Usually ready in about 6 min')).toBeInTheDocument();
    expect(screen.queryByText(/Taking longer than usual/)).toBeNull();
  });

  it('without enough history, gives no number', async () => {
    request.mockResolvedValue({ ...me, operation: at(0) });
    render(<SignupPage />);
    expect(await screen.findByText('Started just now · This can take a few minutes')).toBeInTheDocument();
  });

  it.each([
    [null, 4, false], [null, 6, true],        // never before 5 minutes
    [360, 11, false], [360, 13, true],        // then twice the usual time
  ])('typical %s s, %s min in: slow notice %s', async (typicalSeconds, minutes, slow) => {
    request.mockResolvedValue({ ...me, typicalSeconds, operation: at(minutes) });
    render(<SignupPage />);
    await screen.findByText(/Started/);
    expect(!!screen.queryByText(/Taking longer than usual/)).toBe(slow);
  });
});
