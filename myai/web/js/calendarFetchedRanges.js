// Which date ranges the calendar page has already loaded. Anything that changes the events on the server
// (saving, deleting, syncing) calls `discard`: the ranges are forgotten, and answers to requests that were already
// on their way do not count any more (they were asked for before the change).
export function createFetchedRanges() {
  let ranges = [];
  let generation = 0;
  return {
    covers: (start, end) => ranges.some(([from, to]) => from <= start && to >= end),
    empty: () => ranges.length === 0,
    // The number to note when a request starts and to give back to `add` when its answer arrives.
    current: () => generation,
    // False (and nothing is kept) when the range was discarded while the answer was on its way.
    add(start, end, requested) {
      if (requested !== generation) return false;
      ranges.push([start, end]);
      return true;
    },
    discard() {
      ranges = [];
      generation += 1;
    },
  };
}
