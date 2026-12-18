/**
 * Scheduled blog posts: a post dated in the future is merged and built like any other, but stays
 * out of the blog lists until its date. Build time only finds them (this file, run by
 * docusaurus.config.ts); the pages decide at read time, in the reader's browser, with
 * `useIsPublished`, so a post appears at its date with no rebuild.
 *
 * Only the search index is fixed at build time: a scheduled post is left out of it, and joins it
 * with the first deploy after its date. The post's own page, the RSS feed and the sitemap carry it
 * from the start: anyone with the link can read it early.
 *
 * Plain JS so CI's Node runs its test (scheduled-posts.test.mjs) without a TypeScript step.
 * The browser half is src/lib/use-is-published.ts.
 */
import {readdirSync, readFileSync} from 'node:fs';
import {join} from 'node:path';

/**
 * Every post dated after `now`, as route (no baseUrl, no leading or trailing slash, the shape the
 * search plugin's `ignoreFiles` matches) → its date in ISO form.
 *
 * The route is the one Docusaurus gives the post: `<base>/<slug>` from front matter, else
 * `<base>/YYYY/MM/DD/<name>` from the `YYYY-MM-DD-<name>.md(x)` file name. The date is the front
 * matter's `date`, else the file name's day; a date without a zone is read the way Docusaurus reads
 * it, in the build machine's zone.
 */
/**
 * @param {string} siteDir the docs site's folder
 * @param {string[]} bases the blog instances' folders, which are also their route bases
 * @param {Date} [now]
 * @returns {Record<string, string>}
 */
export function findScheduledPosts(siteDir, bases, now = new Date()) {
  /** @type {Record<string, string>} */
  const scheduled = {};
  for (const base of bases) {
    for (const file of readdirSync(join(siteDir, base))) {
      const named = file.match(/^(\d{4})-(\d{2})-(\d{2})-(.+)\.mdx?$/);
      if (!named) continue;
      const text = readFileSync(join(siteDir, base, file), 'utf-8');
      const front = text.match(/^---\n([\s\S]*?)\n---/)?.[1] ?? '';
      const field = (/** @type {string} */ key) =>
        front.match(new RegExp(`^${key}:\\s*["']?([^"'\\n]+?)["']?\\s*$`, 'm'))?.[1];
      const date = new Date(field('date') ?? `${named[1]}-${named[2]}-${named[3]}`);
      if (!(date > now)) continue;
      const slug = field('slug')?.replace(/^\/|\/$/g, '') ?? `${named[1]}/${named[2]}/${named[3]}/${named[4]}`;
      scheduled[`${base}/${slug}`] = date.toISOString();
    }
  }
  return scheduled;
}
