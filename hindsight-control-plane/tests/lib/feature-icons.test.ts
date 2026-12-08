import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import * as lucide from "lucide-react";
import { describe, expect, it } from "vitest";
import { FEATURE_ICONS } from "@/lib/feature-icons";

const SRC = join(__dirname, "../../src");

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sourceFiles(path);
    return /\.tsx?$/.test(name) ? [path] : [];
  });
}

/** Every name a file imports from lucide-react, with its alias resolved. */
function lucideImports(source: string): string[] {
  const names: string[] = [];
  for (const m of source.matchAll(/import\s*(?:type\s*)?\{([^}]*)\}\s*from\s*["']lucide-react["']/g)) {
    for (const part of m[1].split(",")) {
      const name = part.trim().replace(/^type\s+/, "").split(/\s+as\s+/)[0];
      if (name) names.push(name);
    }
  }
  return names;
}

describe("FEATURE_ICONS", () => {
  it("gives every feature its own icon", () => {
    const byIcon = new Map<unknown, string[]>();
    for (const [feature, icon] of Object.entries(FEATURE_ICONS)) {
      byIcon.set(icon, [...(byIcon.get(icon) ?? []), feature]);
    }
    const shared = [...byIcon.values()].filter((features) => features.length > 1);
    expect(shared).toEqual([]);
  });

  it("is the only way to reach a feature's icon", () => {
    // Compared by component, not name: lucide exports aliases (Home is House).
    const featureOf = new Map<unknown, string>(
      Object.entries(FEATURE_ICONS).map(([feature, icon]) => [icon, feature])
    );
    const raw: string[] = [];
    for (const file of sourceFiles(SRC)) {
      if (file.endsWith("lib/feature-icons.ts")) continue;
      for (const name of lucideImports(readFileSync(file, "utf8"))) {
        const feature = featureOf.get((lucide as Record<string, unknown>)[name]);
        if (feature) raw.push(`${relative(SRC, file)}: ${name} (use FEATURE_ICONS.${feature})`);
      }
    }
    expect(raw).toEqual([]);
  });
});
