import { useCallback, useEffect, useState } from "react";
import { Assets } from "./components/Assets";
import { Decisions } from "./components/Decisions";
import { Fills } from "./components/Fills";
import { CenterStage } from "./components/CenterStage";
import { Portfolio } from "./components/Portfolio";
import { Positions } from "./components/Positions";
import { TopBar } from "./components/TopBar";
import type { FeedState } from "./store";
import { useFeed, type Feed } from "./useFeed";

export interface AppProps {
  feed?: () => Feed; // injected by tests; defaults to the WebSocket feed
  clock?: () => number; // epoch ms
}

const TICK_MS = 1000;

function poolOf(state: FeedState, key: string | null): string | null {
  if (key === null) return null;
  const pool = state.assets.get(key)?.msg.data.pool_address;
  return typeof pool === "string" && pool !== "" ? pool : null;
}

function keyOfPool(state: FeedState, pool: string): string | null {
  for (const [key, entry] of state.assets) {
    if (entry.msg.data.pool_address === pool) return key;
  }
  return null;
}

export function App({ feed, clock = Date.now }: AppProps = {}) {
  // The feed prop is fixed for the life of the app, so the hook order is stable.
  const { state, disconnectedSince } = (feed ?? (() => useFeed({ now: clock })))();
  const [now, setNow] = useState(() => clock());
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [selectedMarket, setSelectedMarket] = useState<string | null>(null);

  // One shared `now`: ticks every second and jumps on each new frame.
  useEffect(() => {
    const id = setInterval(() => setNow(clock()), TICK_MS);
    return () => clearInterval(id);
  }, [clock]);
  useEffect(() => {
    setNow(clock());
  }, [state.lastFrameAt, clock]);

  // A selected asset that left the store clears the whole selection.
  useEffect(() => {
    if (selectedKey !== null && !state.assets.has(selectedKey)) {
      setSelectedKey(null);
      setSelectedMarket(null);
    }
  }, [state.assets, selectedKey]);

  const selectAsset = useCallback(
    (key: string) => {
      setSelectedKey(key);
      setSelectedMarket(poolOf(state, key));
    },
    [state],
  );
  const clearSelection = useCallback(() => {
    setSelectedKey(null);
    setSelectedMarket(null);
  }, []);
  const selectMarket = useCallback(
    (market: string) => {
      setSelectedMarket(market);
      setSelectedKey(keyOfPool(state, market));
    },
    [state],
  );

  return (
    <>
      <TopBar state={state} disconnectedSince={disconnectedSince} now={now} />
      <main className="layout">
      <div className="area-left">
        <Portfolio state={state} now={now} />
      </div>
      <div className="area-center">
        <h2 className="sr-only">Vista central: pipeline 3D y mapa de assets</h2>
        <CenterStage state={state} now={now} selectedKey={selectedKey} onSelect={selectAsset} onDeselect={clearSelection} />
      </div>
      <div className="area-right">
        <Positions state={state} selectedMarket={selectedMarket} onSelect={selectMarket} />
        <Fills state={state} selectedMarket={selectedMarket} onSelect={selectMarket} />
        <Decisions state={state} selectedMarket={selectedMarket} onSelect={selectMarket} />
      </div>
      <div className="area-bottom" id="assets-table">
        <Assets state={state} now={now} selectedKey={selectedKey} onSelect={selectAsset} />
      </div>
      </main>
    </>
  );
}
