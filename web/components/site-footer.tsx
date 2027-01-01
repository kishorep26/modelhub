import { PORTFOLIO_URL, SOURCE_URL } from "@/lib/site";

const link = "underline underline-offset-2 hover:no-underline";

export function SiteFooter() {
  return (
    <footer className="mx-auto max-w-6xl px-4 pb-8 text-sm text-zinc-600 dark:text-zinc-400">
      <p className="border-t border-zinc-200 pt-4 dark:border-zinc-800">
        Made by Kishore Prashanth.{" "}
        <a href={SOURCE_URL} className={link}>
          Source code
        </a>
        ,{" "}
        <a href={`${SOURCE_URL}/blob/main/LICENSE`} className={link}>
          MIT licence
        </a>
        ,{" "}
        <a href={`${SOURCE_URL}#the-two-tenants`} className={link}>
          how the models were measured
        </a>
        ,{" "}
        <a href={PORTFOLIO_URL} className={link}>
          portfolio
        </a>
        .
      </p>
    </footer>
  );
}
