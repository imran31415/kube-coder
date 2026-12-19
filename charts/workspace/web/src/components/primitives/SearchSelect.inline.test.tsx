import { act, fireEvent, render, screen } from '@testing-library/preact';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { SearchSelect, TOUCH_FILTER_MIN } from './SearchSelect';

/**
 * The phone fixes (#904 regressed #819): an `inline` list for transformed
 * containers, and no keyboard summoned on a touch screen. jsdom-style
 * environments do no layout, so the on-screen position itself is pinned by
 * scripts/mobile-pickers-e2e.mjs in real WebKit and Chromium; these pin the
 * behaviour that decides it.
 */

const FEW = [
  { value: 'default', label: 'default' },
  { value: 'opus', label: 'opus' },
  { value: 'sonnet', label: 'sonnet' },
];
const MANY = Array.from({ length: TOUCH_FILTER_MIN + 1 }, (_, i) => ({
  value: `p${i}`,
  label: `project-${i}`,
}));

const realMatchMedia = window.matchMedia;

/** Pretend the primary pointer is a finger (or not). */
function setCoarse(coarse: boolean) {
  window.matchMedia = vi.fn((query: string) => ({
    matches: coarse && query.includes('pointer: coarse'),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia;
}

afterEach(() => {
  window.matchMedia = realMatchMedia;
});

describe('SearchSelect inline mode', () => {
  it('renders the list without fixed coordinates', () => {
    render(<SearchSelect inline ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />);
    fireEvent.click(screen.getByLabelText('Model'));
    const pop = screen.getByRole('listbox', { name: 'Model' }).parentElement as HTMLElement;
    expect(pop.style.top).toBe('');
    expect(pop.style.left).toBe('');
    expect(pop.closest('.ss')?.classList.contains('ss-inline')).toBe(true);
  });

  it('stays open when the window resizes (an Android keyboard opening)', () => {
    render(<SearchSelect inline ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />);
    fireEvent.click(screen.getByLabelText('Model'));
    act(() => { window.dispatchEvent(new Event('resize')); });
    expect(screen.queryByRole('listbox', { name: 'Model' })).not.toBeNull();
  });

  it('stays open when the sheet around it scrolls (iOS revealing a focused box)', () => {
    render(
      <div data-testid="sheet-body" style={{ overflowY: 'auto' }}>
        <SearchSelect inline ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />
      </div>,
    );
    fireEvent.click(screen.getByLabelText('Model'));
    fireEvent.scroll(screen.getByTestId('sheet-body'));
    expect(screen.queryByRole('listbox', { name: 'Model' })).not.toBeNull();
  });

  it('the default (floating) mode still closes on resize — desktop is unchanged', () => {
    render(<SearchSelect ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />);
    fireEvent.click(screen.getByLabelText('Model'));
    act(() => { window.dispatchEvent(new Event('resize')); });
    expect(screen.queryByRole('listbox', { name: 'Model' })).toBeNull();
  });

  it('a tap on an option commits it and closes the list', () => {
    const onChange = vi.fn();
    render(<SearchSelect inline ariaLabel="Model" options={FEW} value="default" onChange={onChange} />);
    fireEvent.click(screen.getByLabelText('Model'));
    fireEvent.mouseDown(screen.getByRole('option', { name: 'opus' }));
    expect(onChange).toHaveBeenCalledWith('opus');
    expect(screen.queryByRole('listbox', { name: 'Model' })).toBeNull();
  });

  it('still closes on a press outside it', () => {
    render(
      <div>
        <button type="button">elsewhere</button>
        <SearchSelect inline ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />
      </div>,
    );
    fireEvent.click(screen.getByLabelText('Model'));
    fireEvent.pointerDown(screen.getByText('elsewhere'));
    expect(screen.queryByRole('listbox', { name: 'Model' })).toBeNull();
  });
});

describe('SearchSelect on a touch screen', () => {
  it('does not focus the filter (no keyboard) and hides it for a short list', () => {
    setCoarse(true);
    render(<SearchSelect ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />);
    fireEvent.click(screen.getByLabelText('Model'));
    expect(screen.getByRole('listbox', { name: 'Model' })).toBeTruthy();
    expect(screen.queryByLabelText('Search Model')).toBeNull();
    expect(document.activeElement?.tagName).not.toBe('INPUT');
  });

  it('counts the empty row toward the threshold', () => {
    setCoarse(true);
    const eight = MANY.slice(0, TOUCH_FILTER_MIN);
    render(<SearchSelect ariaLabel="Project" options={eight} emptyLabel="No project" value="" onChange={() => {}} />);
    fireEvent.click(screen.getByLabelText('Project'));
    expect(screen.getByLabelText('Search Project')).toBeTruthy();
  });

  it('shows the filter for a long list, but leaves it unfocused until tapped', () => {
    setCoarse(true);
    render(<SearchSelect ariaLabel="Project" options={MANY} value="" onChange={() => {}} />);
    fireEvent.click(screen.getByLabelText('Project'));
    const search = screen.getByLabelText('Search Project');
    expect(document.activeElement).not.toBe(search);
    fireEvent.input(search, { target: { value: 'project-8' } });
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['project-8']);
  });

  it('keeps the filter for a picker that accepts a typed value', () => {
    setCoarse(true);
    render(<SearchSelect allowCustom ariaLabel="Folder" options={FEW} value="" onChange={() => {}} />);
    fireEvent.click(screen.getByLabelText('Folder'));
    expect(screen.getByLabelText('Search Folder')).toBeTruthy();
  });

  it('with a mouse the filter is shown and focused, as before', () => {
    setCoarse(false);
    render(<SearchSelect ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />);
    fireEvent.click(screen.getByLabelText('Model'));
    expect(document.activeElement).toBe(screen.getByLabelText('Search Model'));
  });
});

describe('SearchSelect defaultOpen', () => {
  it('shows the list on mount, without a second tap', () => {
    render(<SearchSelect inline defaultOpen ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />);
    expect(screen.getByRole('listbox', { name: 'Model' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Model' }).getAttribute('aria-expanded')).toBe('true');
  });

  it('stays shut when disabled', () => {
    render(<SearchSelect inline defaultOpen disabled ariaLabel="Model" options={FEW} value="default" onChange={() => {}} />);
    expect(screen.queryByRole('listbox', { name: 'Model' })).toBeNull();
  });
});
