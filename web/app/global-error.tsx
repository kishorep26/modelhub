"use client"; // Error boundaries must be Client Components

/** Shown when the layout itself fails, so it cannot rely on the site's styles. */
export default function GlobalError({ retry }: { retry: () => void }) {
  return (
    <html lang="en">
      <body style={{ colorScheme: "light dark", fontFamily: "system-ui, sans-serif", margin: "64px 16px" }}>
        <title>ModelHub stopped working</title>
        <h1>ModelHub stopped working</h1>
        <p>Something went wrong while loading the site.</p>
        <button type="button" onClick={() => retry()}>
          Try again
        </button>
      </body>
    </html>
  );
}
