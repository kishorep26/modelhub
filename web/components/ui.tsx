export function Card({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return (
    <div
      className={`rounded-lg border border-zinc-200 bg-white p-5 dark:border-zinc-800 dark:bg-zinc-900 ${className}`}
    >
      {children}
    </div>
  );
}

export function Badge({ children, tone = "zinc" }: { children: React.ReactNode; tone?: "green" | "amber" | "zinc" | "red" }) {
  const tones = {
    green: "bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300",
    amber: "bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300",
    red: "bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300",
    zinc: "bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300",
  };
  return <span className={`rounded px-2 py-0.5 text-xs font-medium ${tones[tone]}`}>{children}</span>;
}

/** Horizontal bar; value may be negative (drawn leftward from the centre line). */
export function Bar({ value, max, signed = false }: { value: number; max: number; signed?: boolean }) {
  const pct = max > 0 ? Math.min(100, (Math.abs(value) / max) * 100) : 0;
  if (!signed) {
    return (
      <div className="h-2 w-full rounded bg-zinc-100 dark:bg-zinc-800">
        <div className="h-2 rounded bg-sky-600" style={{ width: `${pct}%` }} />
      </div>
    );
  }
  return (
    <div className="relative h-2 w-full rounded bg-zinc-100 dark:bg-zinc-800">
      <div className="absolute top-0 left-1/2 h-2 w-px bg-zinc-400" />
      <div
        className={`absolute top-0 h-2 rounded ${value >= 0 ? "left-1/2 bg-emerald-600" : "right-1/2 bg-rose-600"}`}
        style={{ width: `${pct / 2}%` }}
      />
    </div>
  );
}

export function ApiUnavailable() {
  return (
    <Card className="border-amber-300 dark:border-amber-700">
      <p className="font-medium">The ModelHub API did not answer.</p>
      <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
        On the hosted demo it is probably waking up: refresh in a few seconds. Running it
        yourself? Start the API with <code className="font-mono">docker compose up</code> or{" "}
        <code className="font-mono">uvicorn modelhub.serving.main:app</code>, then refresh.
      </p>
    </Card>
  );
}

export function PageTitle({ title, subtitle }: { title: string; subtitle?: React.ReactNode }) {
  return (
    <div className="mb-6">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      {subtitle ? <p className="mt-1 text-zinc-600 dark:text-zinc-400">{subtitle}</p> : null}
    </div>
  );
}
