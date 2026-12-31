import { Analytics } from "@vercel/analytics/next";
import type { Metadata } from "next";
import Link from "next/link";
import { WarmApi } from "@/components/warm-api";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "ModelHub", template: "%s · ModelHub" },
  description: "A small model training, registry and serving platform.",
};

// Server-only setting (no NEXT_PUBLIC_*): read when the layout renders on the server.
const API_DOCS_URL = process.env.MODELHUB_API_DOCS_URL;

const NAV = [
  { href: "/", label: "Catalog" },
  { href: "/predict/car-price", label: "Car price" },
  { href: "/predict/schools", label: "Schools" },
  { href: "/monitoring", label: "Monitoring" },
];

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen font-sans">
        <header className="border-b border-zinc-200 bg-white dark:border-zinc-800 dark:bg-zinc-900">
          <nav className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
            <Link href="/" className="font-semibold tracking-tight">
              ModelHub
            </Link>
            {NAV.map((n) => (
              <Link
                key={n.href}
                href={n.href}
                className="text-sm text-zinc-600 hover:text-zinc-950 dark:text-zinc-400 dark:hover:text-white"
              >
                {n.label}
              </Link>
            ))}
            {API_DOCS_URL ? (
              <a href={`${API_DOCS_URL}/docs`} className="ml-auto text-sm text-zinc-500 hover:underline">
                API docs
              </a>
            ) : null}
          </nav>
        </header>
        <main className="mx-auto max-w-6xl px-4 py-8">{children}</main>
        <WarmApi />
        <Analytics />
      </body>
    </html>
  );
}
