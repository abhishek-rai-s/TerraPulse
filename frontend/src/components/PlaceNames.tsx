import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

const SHOWN = 10;

/** Place names, shortened to the first ten with a "..." that opens the full list on hover, focus or tap. */
export default function PlaceNames({ label, names }: { label: string; names?: string[] }) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<{ left: number; top: number } | null>(null);
  const wrapper = useRef<HTMLSpanElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const listId = useId();

  useLayoutEffect(() => {
    if (!open) { setPosition(null); return; }
    const anchor = wrapper.current?.getBoundingClientRect();
    const box = list.current?.getBoundingClientRect();
    if (!anchor || !box) return;
    // The list touches the "..." so the pointer can move into it without closing it.
    const above = anchor.bottom + box.height > window.innerHeight - 8 && anchor.top > window.innerHeight - anchor.bottom;
    setPosition({
      left: Math.max(8, Math.min(anchor.right - box.width, window.innerWidth - box.width - 8)),
      top: above ? Math.max(8, anchor.top - box.height) : anchor.bottom,
    });
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const outside = (event: Event) => {
      if (!(event.target instanceof Node && (wrapper.current?.contains(event.target) || list.current?.contains(event.target)))) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") setOpen(false); };
    const close = () => setOpen(false);
    document.addEventListener("pointerdown", outside);
    window.addEventListener("scroll", outside, true);
    window.addEventListener("resize", close);
    window.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      window.removeEventListener("scroll", outside, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("keydown", escape);
    };
  }, [open]);

  if (!names?.length) return <>None identified</>;
  if (names.length <= SHOWN) return <>{names.join(", ")}</>;
  return <>{names.slice(0, SHOWN).join(", ")}{" "}
    <span ref={wrapper} className="place-names-more" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}
      onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget) && !list.current?.contains(event.relatedTarget)) setOpen(false); }}>
      <button type="button" aria-label={`Show all ${names.length} names for ${label}`} aria-expanded={open}
        aria-controls={open ? listId : undefined} onFocus={() => setOpen(true)} onClick={() => setOpen(true)}>
        ... +{names.length - SHOWN} ▾</button>
      {/* Drawn at the page root so no panel, chart window or scroll container can cover or clip it.
          React still treats it as inside the wrapper, so moving the pointer onto it keeps it open. */}
      {open && createPortal(<div ref={list} id={listId} className="place-names-list" role="region" tabIndex={0}
        aria-label={`All names for ${label}`} style={position ?? { left: -10000, top: 0 }}>
        <b>{label}: {names.length}</b>
        <ul>{names.map((name, index) => <li key={`${name}-${index}`}>{name}</li>)}</ul>
      </div>, document.body)}
    </span></>;
}
