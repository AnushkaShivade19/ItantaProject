import { useState } from "react";
import { Plugs, Package, AppWindow } from "@phosphor-icons/react";
import Composer from "./Composer";

const KINDS = [
  { id: "api", label: "API", icon: Plugs, prefix: "A Python FastAPI service: " },
  { id: "lib", label: "Library", icon: Package, prefix: "A Python library: " },
  { id: "full", label: "Full-stack", icon: AppWindow, prefix: "A FastAPI backend with a React frontend: " },
];

/** Landing: one prompt, nothing else. */
export default function Home({ onStarted }) {
  const [kind, setKind] = useState("api");
  const k = KINDS.find((x) => x.id === kind);
  return (
    <div className="home" data-testid="home">
      <div className="home-sky" aria-hidden="true" />
      <div className="relative w-full max-w-3xl px-4">
        <h1 className="home-title">Start with one prompt.<span className="caret" aria-hidden="true" /></h1>
        <div className="home-tabs" role="tablist" aria-label="Project type">
          {KINDS.map(({ id, label, icon: Icon }) => (
            <button key={id} type="button" role="tab" aria-selected={kind === id} className="home-tab" data-active={kind === id}
              onClick={() => setKind(id)}>
              <Icon size={15} weight={kind === id ? "fill" : "regular"} /> {label}
            </button>
          ))}
        </div>
        <Composer hero onStarted={onStarted} prefix={k.prefix} placeholder="Describe your idea…" />
      </div>
    </div>
  );
}
