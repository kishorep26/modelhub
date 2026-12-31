"use client";

import { useEffect } from "react";

// Shared by every <WarmApi /> on the page, so navigating between pages doesn't re-send it.
let lastSent = 0;
const EVERY_MS = 60_000;

/**
 * Wakes the ModelHub API as soon as a visitor arrives.
 *
 * Pages are served from the CDN, so the API (a serverless function that may be cold, with
 * a database that may be asleep) isn't touched until someone presses Predict. This sends
 * one background request on arrival, and again when a prediction form opens, so the model
 * is loading while the visitor reads and fills in the form. Best effort: if it fails, the
 * prediction itself still works, only slower.
 */
export function WarmApi() {
  useEffect(() => {
    const now = Date.now();
    if (now - lastSent < EVERY_MS) return;
    lastSent = now;
    fetch("/api/warm", { method: "POST", keepalive: true }).catch(() => undefined);
  }, []);
  return null;
}
