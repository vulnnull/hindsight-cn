import {useEffect, useState} from 'react';
import useDocusaurusContext from '@docusaurus/useDocusaurusContext';

/**
 * Whether a blog post's date has come, decided in the reader's browser (see scripts/scheduled-posts.mjs).
 *
 * The server render and the first browser render hide every scheduled post, so they match and
 * hydration stays clean; once mounted, the hook reads the clock and shows the ones now due.
 */
export function useIsPublished(): (permalink: string) => boolean {
  const {siteConfig} = useDocusaurusContext();
  const scheduled = (siteConfig.customFields?.scheduledPosts ?? {}) as Record<string, string>;
  const [now, setNow] = useState<number | null>(null);
  useEffect(() => setNow(Date.now()), []);
  // Takes a permalink (with the baseUrl) or a site-relative link like the sidebar pins'.
  return (permalink) => {
    const {baseUrl} = siteConfig;
    const path = permalink.startsWith(baseUrl) ? permalink.slice(baseUrl.length) : permalink;
    const route = path.replace(/^\/|\/$/g, '');
    const date = scheduled[route];
    return !date || (now !== null && Date.parse(date) <= now);
  };
}
