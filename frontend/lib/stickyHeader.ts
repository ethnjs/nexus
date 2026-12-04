/**
 * Ref for a table's `.header` row that keeps it pinned to the top of the page
 * while the rest of its table is on screen.
 *
 * The header is `position: sticky` (Table.module.css), but every table card
 * scrolls sideways (`.scroll`), and overflow-x: auto makes the card the
 * header's scroll container on both axes, so sticky would only stick within a
 * card that never scrolls vertically. So while the table fits its card, the
 * card is switched to overflow-x: clip, which isn't a scroll container, and
 * sticky pins against the page. Only a table wider than its card keeps
 * sideways scrolling, and there the header is translated instead, by an
 * animation on the scroller's ScrollTimeline so it moves on the compositor in
 * step with the scroll. Without ScrollTimeline it's set per frame, a frame
 * behind a fast scroll.
 */
declare const ScrollTimeline:
  | (new (options: {
      source: Element;
      axis: "block";
    }) => AnimationTimeline)
  | undefined;

export function stickyHeader(header: HTMLElement | null) {
  if (!header) return;
  const table = header.parentElement;
  const card = table?.parentElement;
  if (!table || !card) return;
  // Only a `.scroll` card is switched; anything else is left as it is.
  const cardScrolls = getComputedStyle(card).overflowX === "auto";
  let fits = true;
  let scroller: HTMLElement | null = null;
  let scrollerPaddingTop = "";
  let offset = 0;
  let frame = 0;
  let pinned: Animation | null = null;
  let pinnedSource: HTMLElement | null = null;
  let pinnedAt = [0, 0, 0];
  let content: Element[] = [];
  // Scrolling moves things without changing these, so only a resize or a column change re-measures.
  let stale = true;

  // The table's own scrollWidth rather than the card's, which clip would
  // hide, so this never has to switch the card back to measure. Not
  // offsetWidth: grid tracks (`minmax(max-content, …)`) can overflow the
  // table's own box, which stays at the card's width.
  function measureFit() {
    if (!table || !card || !cardScrolls) return;
    const style = getComputedStyle(card);
    const content =
      card.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    fits = table.scrollWidth <= content + 0.5;
    const overflowX = fits ? "clip" : "";
    if (card.style.overflowX !== overflowX) card.style.overflowX = overflowX;
  }

  function verticalScroller(): HTMLElement | null {
    for (let el = card?.parentElement; el; el = el.parentElement) {
      const { overflowY } = getComputedStyle(el);
      if ((overflowY === "auto" || overflowY === "scroll") && el.scrollHeight > el.clientHeight)
        return el;
    }
    return null;
  }

  function setOffset(next: number) {
    if (!header || next === offset) return;
    offset = next;
    header.style.transform = offset ? `translateY(${offset}px)` : "";
  }

  function unpin() {
    pinned?.cancel();
    pinned = null;
    pinnedSource = null;
  }

  // Translates by clamp(scrollTop - start, 0, room), as keyframes over the
  // timeline's 0..max scroll range. Changes are applied to the running
  // animation, since a replacement renders a frame untranslated before it starts.
  function pin(source: HTMLElement, start: number, room: number) {
    if (!header || typeof ScrollTimeline === "undefined") return;
    const max = source.scrollHeight - source.clientHeight;
    if (max <= 0) return unpin();
    const at = [start, room, max];
    if (pinned && source === pinnedSource && at.every((n, i) => Math.abs(n - pinnedAt[i]) < 0.5))
      return;
    pinnedAt = at;
    const stops = [0, start, start + room, max].filter((s) => s >= 0 && s <= max);
    const keyframes = stops
      .sort((a, b) => a - b)
      .map((s) => ({
        offset: s / max,
        transform: `translateY(${Math.max(0, Math.min(s - start, room))}px)`,
      }));
    if (pinned?.effect instanceof KeyframeEffect && source === pinnedSource) {
      pinned.effect.setKeyframes(keyframes);
      return;
    }
    pinned?.cancel();
    pinnedSource = source;
    pinned = header.animate(keyframes, {
      timeline: new ScrollTimeline({ source, axis: "block" }),
      fill: "both",
    });
  }

  function measure() {
    measureFit();
    scroller = verticalScroller();
    scrollerPaddingTop = scroller ? getComputedStyle(scroller).paddingTop : "";
    // Content added or resized elsewhere in the scroller moves the table or changes
    // the scroll range without a scroll event, and the pinned keyframes depend on both.
    const next = scroller ? [...scroller.children] : [];
    if (next.length === content.length && next.every((el, i) => el === content[i])) return;
    contentObserver.disconnect();
    contentList.disconnect();
    content = next;
    for (const el of content) contentObserver.observe(el);
    if (scroller) contentList.observe(scroller, { childList: true });
  }

  function place() {
    frame = 0;
    if (!header || !table || !card) return;
    // No scroller yet but a scroll happened: content elsewhere may have made the page scroll.
    if (stale || !scroller) {
      measure();
      stale = false;
    }
    const scrollerTop = scroller?.getBoundingClientRect().top ?? 0;
    if (fits) {
      // Sticky measures from inside the scroller's padding (main's 22px), so
      // without this the header pins that far below the top bar.
      const top = scroller ? `-${scrollerPaddingTop}` : "";
      if (header.style.top !== top) header.style.top = top;
      setOffset(0);
      unpin();
      header.dataset.stuck =
        scroller && header.getBoundingClientRect().top <= scrollerTop + 0.5 ? "true" : "";
      return;
    }
    if (scroller && typeof ScrollTimeline !== "undefined") {
      // The header is the table's first row, so its untranslated top is the table's.
      const tableRect = table.getBoundingClientRect();
      const start = scroller.scrollTop + tableRect.top - scrollerTop;
      pin(scroller, start, tableRect.height - header.offsetHeight);
      header.dataset.stuck = scroller.scrollTop > start ? "true" : "";
      return;
    }
    unpin();
    let next = 0;
    if (scroller) {
      const naturalTop = header.getBoundingClientRect().top - offset;
      const room = table.getBoundingClientRect().bottom - header.offsetHeight - naturalTop;
      next = Math.max(0, Math.min(scrollerTop - naturalTop, room));
    }
    setOffset(next);
    header.dataset.stuck = next ? "true" : "";
  }

  const schedule = () => {
    if (!frame) frame = requestAnimationFrame(place);
  };
  const remeasure = () => {
    stale = true;
    schedule();
  };

  // Capture, since scroll events don't bubble and the scroller is an ancestor.
  document.addEventListener("scroll", schedule, { capture: true, passive: true });
  // A taller window can stop the scroller scrolling without resizing the table or card.
  window.addEventListener("resize", remeasure);
  const observer = new ResizeObserver(remeasure);
  observer.observe(table);
  observer.observe(card);
  const contentObserver = new ResizeObserver(remeasure);
  const contentList = new MutationObserver(remeasure);
  // grid-template-columns is set inline, and a column turned on may not resize anything.
  const columns = new MutationObserver(remeasure);
  columns.observe(table, { attributes: true, attributeFilter: ["style"] });
  // ...and on an `.animatedTracks` table it only settles when the transition ends.
  table.addEventListener("transitionend", remeasure);
  schedule();

  return () => {
    document.removeEventListener("scroll", schedule, { capture: true });
    window.removeEventListener("resize", remeasure);
    observer.disconnect();
    contentObserver.disconnect();
    contentList.disconnect();
    columns.disconnect();
    table.removeEventListener("transitionend", remeasure);
    cancelAnimationFrame(frame);
    unpin();
    if (cardScrolls) card.style.overflowX = "";
  };
}
