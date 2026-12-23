import { createContext, useContext, useRef, useState } from 'react';
import type { CSSProperties, KeyboardEvent, ReactNode } from 'react';

export type Theme = 'alabaster' | 'control-room';
export const ThemeContext = createContext<Theme>('alabaster');
export const useTheme = () => useContext(ThemeContext);

const min = 156, max = 400;
const constrain = (value: number) => Math.max(min, Math.min(max, value));

function Divider({ label, width, change, direction }: {
  label: string; width: number; change(value: number): void; direction: number;
}) {
  const origin = useRef<{ x: number; width: number } | null>(null);
  function keyboard(event: KeyboardEvent) {
    const shift = event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowRight' ? 1 : 0;
    if (shift) { event.preventDefault(); change(constrain(width + shift * direction * 16)); }
    if (event.key === 'Home') { event.preventDefault(); change(min); }
    if (event.key === 'End') { event.preventDefault(); change(max); }
  }
  return <div className="divider" role="separator" aria-label={label} aria-orientation="vertical"
    tabIndex={0} aria-valuemin={min} aria-valuemax={max} aria-valuenow={width} onKeyDown={keyboard}
    onPointerDown={event => {
      origin.current = { x: event.clientX, width };
      event.currentTarget.setPointerCapture(event.pointerId);
    }}
    onPointerMove={event => {
      const start = origin.current;
      if (start) change(constrain(start.width + (event.clientX - start.x) * direction));
    }}
    onLostPointerCapture={() => { origin.current = null; }} />;
}

export function EngineeringSplit({ left, right, children, className = '' }: {
  left?: ReactNode; right?: ReactNode; children: ReactNode; className?: string;
}) {
  const [leftWidth, leftSize] = useState(208);
  const [rightWidth, rightSize] = useState(288);
  return <div className={`engineering-split ${className}`}
    style={{ '--left-width': `${left ? leftWidth : 0}px`, '--right-width': `${right ? rightWidth : 0}px`,
      '--left-handle': left ? '7px' : '0px', '--right-handle': right ? '7px' : '0px' } as CSSProperties}>
    {left && <><aside className="left-pane">{left}</aside>
      <Divider label="Resize left panel" width={leftWidth} change={leftSize} direction={1} /></>}
    <div className="center-pane">{children}</div>
    {right && <><Divider label="Resize inspector" width={rightWidth} change={rightSize} direction={-1} />
      <aside className="right-pane">{right}</aside></>}
  </div>;
}

export function keyboardTarget(target: EventTarget | null) {
  return target instanceof HTMLElement && Boolean(target.closest(
    'input, textarea, select, button, a, summary, dialog, [contenteditable], [role=separator]',
  ));
}
