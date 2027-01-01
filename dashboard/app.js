const $ = (id) => document.getElementById(id);

const elements = {
  datasetStatus: $("dataset-status"),
  totalWinners: $("total-winners"),
  closedShare: $("closed-share"),
  closedCount: $("closed-count"),
  openShare: $("open-share"),
  openCount: $("open-count"),
  meanSimilarity: $("mean-similarity"),
  structureClosedBar: $("structure-closed-bar"),
  structureOpenBar: $("structure-open-bar"),
  structureClosedValue: $("structure-closed-value"),
  structureOpenValue: $("structure-open-value"),
  topYaku: $("top-yaku"),
  previous: $("previous-hand"),
  next: $("next-hand"),
  random: $("random-hand"),
  jumpForm: $("jump-form"),
  handNumber: $("hand-number"),
  position: $("hand-position"),
  progress: $("hand-progress"),
  loading: $("loading-state"),
  error: $("error-state"),
  view: $("hand-view"),
  winType: $("win-type"),
  winnerSeat: $("winner-seat"),
  winningTile: $("winning-tile"),
  gameId: $("game-id"),
  handId: $("hand-id"),
  similarityValue: $("similarity-value"),
  similarityBar: $("similarity-bar"),
  tileDeltaLabel: $("tile-delta-label"),
  initialCount: $("initial-count"),
  finalCount: $("final-count"),
  initialTiles: $("initial-tiles"),
  finalClosed: $("final-closed"),
  meldSection: $("meld-section"),
  finalMelds: $("final-melds"),
  yakuList: $("yaku-list"),
  meldStatus: $("meld-status"),
};

const WIND_NAMES = ["East", "South", "West", "North"];

function windForSeat(seat, dealerSeat) {
  return WIND_NAMES[(seat - dealerSeat + 4) % 4];
}

function windForRound(roundNum) {
  return WIND_NAMES[Math.floor(roundNum / 4)] || "Unknown";
}

let totalWinners = 0;
let currentIndex = 0;
let requestSequence = 0;

function formatCount(value) {
  return Number(value).toLocaleString();
}

function formatPercent(value) {
  return `${(Number(value) * 100).toFixed(1)}%`;
}

async function fetchJson(url) {
  const response = await fetch(url);
  const payload = await response.json();
  if (!response.ok) {
    throw new Error(payload.error || `Request failed (${response.status}).`);
  }
  return payload;
}

function setText(element, value) {
  element.textContent = value;
}

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function renderStats(stats) {
  totalWinners = stats.total_winners;
  setText(elements.datasetStatus, `${formatCount(totalWinners)} winning hands ready`);
  setText(elements.totalWinners, formatCount(totalWinners));
  elements.handNumber.max = String(totalWinners);

  const all = stats.hand_structures.find((row) => row.hand_structure === "all");
  const closed = stats.hand_structures.find((row) => row.hand_structure === "closed");
  const open = stats.hand_structures.find((row) => row.hand_structure === "open");

  if (all) {
    setText(
      elements.meanSimilarity,
      formatPercent(all.mean_multiset_jaccard_similarity),
    );
  }
  if (closed) {
    setText(elements.closedShare, formatPercent(closed.winner_share));
    setText(elements.closedCount, `${formatCount(closed.winner_count)} wins`);
    elements.structureClosedBar.style.width = formatPercent(closed.winner_share);
    setText(elements.structureClosedValue, formatPercent(closed.winner_share));
  }
  if (open) {
    setText(elements.openShare, formatPercent(open.winner_share));
    setText(elements.openCount, `${formatCount(open.winner_count)} wins`);
    elements.structureOpenBar.style.width = formatPercent(open.winner_share);
    setText(elements.structureOpenValue, formatPercent(open.winner_share));
  }

  elements.topYaku.replaceChildren();
  for (const combination of stats.top_core_yaku) {
    const item = makeElement("li");
    item.append(
      makeElement("span", "top-yaku-name", combination.combination_label),
      makeElement("span", "top-yaku-share", formatPercent(combination.winner_share)),
    );
    item.title = `${formatCount(combination.winner_count)} winners`;
    elements.topYaku.append(item);
  }
}

function tileSuit(tile) {
  const base = tile.endsWith("0") ? tile.slice(0, -1) : tile;
  return base.slice(-1);
}

function tileImagePath(tile) {
  const base = tile.endsWith("0") ? tile.slice(0, -1) : tile;
  const match = /^([1-9])([mpsz])$/.exec(base);
  if (!match) {
    throw new Error(`Unsupported Mahjong tile: ${tile}`);
  }

  const [, rankText, suit] = match;
  const rank = Number(rankText);
  if (suit === "z" && rank > 7) {
    throw new Error(`Unsupported Mahjong tile: ${tile}`);
  }
  const family = {
    m: "w",
    p: "t",
    s: "s",
  }[suit];
  const imageName =
    suit === "z"
      ? rank <= 4
        ? `MJf${rank}-.svg`
        : `MJd${8 - rank}-.svg`
      : `MJ${family}${rank}-.svg`;
  return `/tiles/${imageName}`;
}

function tileState(tile, remainingRetained, fallback) {
  const count = remainingRetained.get(tile) || 0;
  if (count > 0) {
    remainingRetained.set(tile, count - 1);
    return "retained";
  }
  return fallback;
}

function renderTile(tile, state) {
  const suit = tileSuit(tile);
  const stateClass = state === "called" ? "tile--called" : `tile--${state}`;
  const tileElement = makeElement(
    "div",
    `tile tile--${suit === "z" ? "honor" : suit === "m" ? "man" : suit === "p" ? "pin" : "sou"} ${stateClass}${tile.endsWith("0") ? " tile--red" : ""}`,
  );
  const stateLabel = {
    retained: "kept",
    removed: "not in final",
    added: "final-only",
    called: "called from another player",
  }[state];
  tileElement.title = `${tile} · ${stateLabel}`;
  tileElement.setAttribute("aria-label", tileElement.title);
  const artwork = makeElement("img", "tile-art");
  artwork.src = tileImagePath(tile);
  artwork.alt = "";
  artwork.setAttribute("aria-hidden", "true");
  artwork.draggable = false;
  tileElement.append(artwork);
  if (state === "removed" || state === "added") {
    tileElement.append(makeElement("span", "tile-state", state === "removed" ? "−" : "+"));
  }
  return tileElement;
}

function countTiles(tiles) {
  const counts = new Map();
  for (const tile of tiles) counts.set(tile, (counts.get(tile) || 0) + 1);
  return counts;
}

function renderTileList(container, tiles, retainedCounts, fallbackState) {
  container.replaceChildren();
  for (const tile of tiles) {
    container.append(
      renderTile(tile, tileState(tile, retainedCounts, fallbackState)),
    );
  }
}

function renderMelds(detail, retainedCounts) {
  elements.finalMelds.replaceChildren();
  const melds = detail.final_melds || [];
  elements.meldSection.hidden = melds.length === 0;

  for (const meld of melds) {
    const group = makeElement("div", "meld-group");
    const heading = makeElement("div", "meld-group-heading");
    heading.append(makeElement("span", "meld-kind", meld.kind));
    if (meld.source_seat !== null) {
      heading.append(
        makeElement(
          "span",
          "meld-source",
          `from ${windForSeat(meld.source_seat, detail.dealer_seat)}`,
        ),
      );
    } else {
      heading.append(makeElement("span", "meld-source", "concealed"));
    }

    const tiles = makeElement("div", "meld-tiles");
    let calledMarked = false;
    for (const tile of meld.tiles) {
      const called =
        !calledMarked &&
        meld.called_tile !== null &&
        tile === meld.called_tile;
      if (called) calledMarked = true;
      tiles.append(
        renderTile(
          tile,
          called ? "called" : tileState(tile, retainedCounts, "added"),
        ),
      );
    }
    group.append(heading, tiles);
    elements.finalMelds.append(group);
  }
}

function renderYaku(detail) {
  elements.yakuList.replaceChildren();
  for (let index = 0; index < detail.yaku_ids.length; index += 1) {
    const chip = makeElement("span", "yaku-chip");
    chip.append(
      makeElement(
        "span",
        "",
        detail.yaku_names[index],
      ),
      makeElement("small", "", `${detail.yaku_han[index]} han · ID ${detail.yaku_ids[index]}`),
    );
    elements.yakuList.append(chip);
  }
}

function renderHand(detail) {
  const initial = detail.initial_hand || [];
  const finalClosed = detail.final_closed_hand || [];
  const retainedCounts = countTiles(detail.retained_tiles || []);

  setText(elements.position, `${formatCount(detail.row_index + 1)} / ${formatCount(totalWinners)}`);
  setText(elements.winType, detail.win_type || "WIN");
  setText(
    elements.winnerSeat,
    `${windForSeat(detail.seat, detail.dealer_seat)} seat wind · ${windForRound(detail.round_num)} round wind`,
  );
  setText(elements.winningTile, detail.winning_tile || "—");
  setText(elements.gameId, detail.game_id);
  setText(elements.handId, detail.hand_id);
  setText(elements.similarityValue, formatPercent(detail.multiset_jaccard_similarity));
  elements.similarityBar.style.width = formatPercent(detail.multiset_jaccard_similarity);
  elements.similarityBar.parentElement.setAttribute(
    "aria-valuenow",
    String(Math.round(detail.multiset_jaccard_similarity * 100)),
  );
  setText(
    elements.tileDeltaLabel,
    `${detail.retained_tile_count} retained · ${detail.removed_tile_count} removed · ${detail.added_tile_count} added`,
  );
  setText(elements.initialCount, `${formatCount(initial.length)} tiles`);
  setText(elements.finalCount, `${formatCount(detail.final_hand_tiles?.length || 0)} tiles`);
  renderTileList(elements.initialTiles, initial, new Map(retainedCounts), "removed");
  renderTileList(elements.finalClosed, finalClosed, retainedCounts, "added");
  renderMelds(detail, retainedCounts);
  renderYaku(detail);

  const calls = detail.has_open_calls ? "Open calls" : "Closed hand";
  setText(
    elements.meldStatus,
    `${calls} · ${detail.meld_count} meld${detail.meld_count === 1 ? "" : "s"}`,
  );
  elements.handNumber.value = String(detail.row_index + 1);
  elements.previous.disabled = detail.row_index === 0;
  elements.next.disabled = detail.row_index >= totalWinners - 1;
  elements.random.disabled = totalWinners < 2;
  elements.progress.style.width = `${((detail.row_index + 1) / totalWinners) * 100}%`;
}

async function loadHand(index) {
  if (totalWinners === 0) return;
  const safeIndex = Math.max(0, Math.min(totalWinners - 1, index));
  const sequence = ++requestSequence;
  elements.view.hidden = true;
  elements.error.hidden = true;
  elements.loading.hidden = false;

  try {
    const detail = await fetchJson(`/api/hands/${safeIndex}`);
    if (sequence !== requestSequence) return;
    currentIndex = detail.row_index;
    renderHand(detail);
    elements.view.hidden = false;
  } catch (error) {
    if (sequence !== requestSequence) return;
    setText(elements.error, error.message);
    elements.error.hidden = false;
  } finally {
    if (sequence === requestSequence) elements.loading.hidden = true;
  }
}

async function startDashboard() {
  try {
    const stats = await fetchJson("/api/stats");
    renderStats(stats);
    await loadHand(0);
  } catch (error) {
    elements.loading.hidden = true;
    setText(elements.error, error.message);
    elements.error.hidden = false;
  }
}

elements.previous.addEventListener("click", () => loadHand(currentIndex - 1));
elements.next.addEventListener("click", () => loadHand(currentIndex + 1));
elements.random.addEventListener("click", () => {
  loadHand(Math.floor(Math.random() * totalWinners));
});
elements.jumpForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const requestedNumber = Number(elements.handNumber.value);
  if (!Number.isInteger(requestedNumber) || requestedNumber < 1) {
    elements.handNumber.setCustomValidity("Enter a hand number starting at 1.");
    elements.handNumber.reportValidity();
    return;
  }
  elements.handNumber.setCustomValidity("");
  loadHand(requestedNumber - 1);
});
elements.handNumber.addEventListener("input", () => {
  elements.handNumber.setCustomValidity("");
});
document.addEventListener("keydown", (event) => {
  if (
    event.target instanceof HTMLElement &&
    event.target.closest("input, button, textarea, select")
  ) {
    return;
  }
  if (event.key === "ArrowLeft") loadHand(currentIndex - 1);
  if (event.key === "ArrowRight") loadHand(currentIndex + 1);
});

startDashboard();
