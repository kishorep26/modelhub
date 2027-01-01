import { Card, PageTitle } from "@/components/ui";

/** Monitoring is always live, so it can wait on a cold API: show the frame straight away. */
export default function MonitoringLoading() {
  return (
    <>
      <PageTitle title="Monitoring" subtitle="Reading the last 24 hours from the prediction log…" />
      <div className="grid gap-4 md:grid-cols-2" aria-busy="true">
        {[0, 1].map((i) => (
          <Card key={i}>
            <div className="h-5 w-40 animate-pulse motion-reduce:animate-none rounded bg-zinc-200 dark:bg-zinc-800" />
            <div className="mt-4 h-24 animate-pulse motion-reduce:animate-none rounded bg-zinc-100 dark:bg-zinc-800/60" />
          </Card>
        ))}
      </div>
    </>
  );
}
