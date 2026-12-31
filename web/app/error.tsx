"use client"; // Error boundaries must be Client Components

import { useEffect } from "react";
import { Card } from "@/components/ui";

/** Shown when a page can't load its data, most often because the API is still waking up. */
export default function PageError({ error, retry }: { error: unknown; retry: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);
  return (
    <Card className="border-amber-300 dark:border-amber-700">
      <p className="font-medium">This page could not load its data.</p>
      <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">
        The ModelHub API did not answer in time. On the hosted demo it is probably waking up,
        which takes a few seconds.
      </p>
      <button
        type="button"
        onClick={() => retry()}
        className="mt-4 rounded bg-sky-700 px-3 py-1.5 text-sm font-medium text-white hover:bg-sky-800"
      >
        Try again
      </button>
    </Card>
  );
}
