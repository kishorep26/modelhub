import type { Metadata } from "next";

export const SITE_URL = "https://modelhub-web-theta.vercel.app";
export const SOURCE_URL = "https://github.com/kishorep26/modelhub";
export const PORTFOLIO_URL = "https://kishore-prashanth.vercel.app";

/** The title, description, address and sharing tags of one page. */
export function pageMetadata(title: string, description: string, path: string): Metadata {
  const full = path === "/" ? title : `${title}, ModelHub`;
  return {
    title: path === "/" ? { absolute: title } : title,
    description,
    alternates: { canonical: path },
    openGraph: {
      type: "website",
      siteName: "ModelHub",
      title: full,
      description,
      url: path,
      // A page's own sharing tags replace the layout's, so the picture is named again here.
      images: [{ url: "/opengraph-image.png", width: 1200, height: 630, alt: "ModelHub. A small model training, registry and serving platform." }],
    },
  };
}
