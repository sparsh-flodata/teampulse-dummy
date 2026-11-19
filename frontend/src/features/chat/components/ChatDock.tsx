import {
  useEffect,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { Link } from "@tanstack/react-router";
import { ArrowUpRight, Maximize2, Minus, MessageSquare, X } from "lucide-react";
import { ChatWorkspace } from "./ChatWorkspace";

const STORAGE_KEY = "teampulse.chatDock";
const MIN_W = 300;
const MIN_H = 360;
const DEFAULT_W = 380;
const DEFAULT_H = 520;

type DockState = {
  open: boolean;
  minimized: boolean;
  /** Desired size. Rendered size is clamped to the viewport, but the saved value is kept. */
  width: number;
  height: number;
};
type Edge = "top" | "left" | "corner";

const initialDock: DockState = {
  open: false,
  minimized: false,
  width: DEFAULT_W,
  height: DEFAULT_H,
};

function readDock(): DockState {
  try {
    const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "null");
    if (raw && typeof raw === "object") {
      return {
        open: !!raw.open,
        minimized: !!raw.minimized,
        width: Number(raw.width) || DEFAULT_W,
        height: Number(raw.height) || DEFAULT_H,
      };
    }
  } catch {
    // Storage can be blocked; fall back to defaults.
  }
  return initialDock;
}

function writeDock(state: DockState) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  } catch {
    // Ignore: the window still works without persistence.
  }
}

function clampSize(
  width: number,
  height: number,
  viewport: { w: number; h: number },
) {
  const maxW = Math.max(MIN_W, Math.round(viewport.w * 0.9));
  const maxH = Math.max(MIN_H, Math.round(viewport.h * 0.9));
  return {
    width: Math.round(Math.min(Math.max(width, MIN_W), maxW)),
    height: Math.round(Math.min(Math.max(height, MIN_H), maxH)),
  };
}

/** Quick-access chat window docked bottom-right on every page except /chat. */
export function ChatDock() {
  const [dock, setDock] = useState(readDock);
  const [viewport, setViewport] = useState({
    w: window.innerWidth,
    h: window.innerHeight,
  });

  useEffect(() => {
    writeDock(dock);
  }, [dock]);

  useEffect(() => {
    const onResize = () =>
      setViewport({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const size = clampSize(dock.width, dock.height, viewport);

  function startResize(edge: Edge) {
    return (e: ReactPointerEvent<HTMLDivElement>) => {
      if (e.button !== 0) return;
      e.preventDefault();
      const startX = e.clientX;
      const startY = e.clientY;
      const startW = size.width;
      const startH = size.height;
      const move = (ev: PointerEvent) => {
        // The window is anchored bottom-right, so dragging left or up grows it.
        const dx = startX - ev.clientX;
        const dy = startY - ev.clientY;
        const next = clampSize(
          edge === "top" ? startW : startW + dx,
          edge === "left" ? startH : startH + dy,
          viewport,
        );
        setDock((d) => ({ ...d, ...next }));
      };
      const done = () => {
        window.removeEventListener("pointermove", move);
        window.removeEventListener("pointerup", done);
        window.removeEventListener("pointercancel", done);
      };
      window.addEventListener("pointermove", move);
      window.addEventListener("pointerup", done);
      window.addEventListener("pointercancel", done);
    };
  }

  if (!dock.open) {
    return (
      <button
        className="chat-dock-launcher"
        aria-label="Open Pulse chat"
        onClick={() => setDock((d) => ({ ...d, open: true, minimized: false }))}
      >
        <MessageSquare size={18} />
        <span>Pulse</span>
      </button>
    );
  }

  return (
    <section
      className={"chat-dock" + (dock.minimized ? " is-minimized" : "")}
      aria-label="Pulse chat window"
      style={
        {
          "--dock-w": size.width + "px",
          "--dock-h": size.height + "px",
        } as CSSProperties
      }
    >
      {!dock.minimized && (
        <>
          <div
            className="chat-dock-handle handle-top"
            aria-hidden="true"
            onPointerDown={startResize("top")}
          />
          <div
            className="chat-dock-handle handle-left"
            aria-hidden="true"
            onPointerDown={startResize("left")}
          />
          <div
            className="chat-dock-handle handle-corner"
            aria-hidden="true"
            onPointerDown={startResize("corner")}
          />
        </>
      )}
      <header className="chat-dock-header">
        <span className="chat-dock-title">
          <MessageSquare size={15} />
          Pulse
        </span>
        <div className="chat-dock-actions">
          <Link
            to="/chat"
            className="chat-dock-full"
            aria-label="Open full chat"
          >
            <ArrowUpRight size={13} />
            <span>Open full chat</span>
          </Link>
          <button
            className="icon-button"
            aria-label={dock.minimized ? "Restore chat" : "Minimize chat"}
            onClick={() => setDock((d) => ({ ...d, minimized: !d.minimized }))}
          >
            {dock.minimized ? <Maximize2 size={15} /> : <Minus size={15} />}
          </button>
          <button
            className="icon-button"
            aria-label="Close chat"
            onClick={() => setDock((d) => ({ ...d, open: false }))}
          >
            <X size={15} />
          </button>
        </div>
      </header>
      {/* Stays mounted while minimized so a send in flight is not lost. */}
      <div className="chat-dock-body" hidden={dock.minimized}>
        <ChatWorkspace compact />
      </div>
    </section>
  );
}
