import type { MetadataRoute } from "next";
import { SITE_URL } from "@/lib/site";

const PATHS = [
  "/",
  "/predict/car-price",
  "/predict/schools",
  "/models/car-price",
  "/models/school-recommender",
  "/monitoring",
];

export default function sitemap(): MetadataRoute.Sitemap {
  return PATHS.map((path) => ({ url: new URL(path, SITE_URL).href }));
}
