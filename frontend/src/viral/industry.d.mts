import type { Brief } from "./blueprint.mjs";
export type Industry = {
  format: "superip.industry/1";
  name: string;
  position: string;
  materials: string[];
  intent: string[];
  negative: string[];
  criteria: { consult: string; appointment: string; sale: string };
  avoid: string[];
  failures: string[];
  brief: Brief;
};
export type UseFilters = (value: { name: string; intent: string; negative: string }) => void;
export function validateIndustry(value: unknown): Industry;
export function warningsFor(value: Industry): string[];
export function filtersFor(value: Industry): Parameters<UseFilters>[0];
