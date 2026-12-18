// Run: node --test hindsight-docs/scripts/scheduled-posts.test.mjs
import {test} from 'node:test';
import assert from 'node:assert/strict';
import {mkdirSync, mkdtempSync, rmSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {findScheduledPosts} from './scheduled-posts.mjs';

test('finds the posts dated after now, under the routes Docusaurus gives them', () => {
  const site = mkdtempSync(join(tmpdir(), 'scheduled-posts-'));
  try {
    mkdirSync(join(site, 'blog'));
    mkdirSync(join(site, 'guides'));
    const post = (dir, file, front) => writeFileSync(join(site, dir, file), `---\n${front}\n---\n\nbody\n`);
    post('blog', '2026-12-10-old.md', 'title: Old');
    post('blog', '2026-12-23-by-name.md', 'title: By file name');
    post('blog', '2026-12-01-moved.mdx', 'date: 2026-12-24T09:00:00Z\nslug: "/2026/12/24/custom"');
    post('blog', '2026-12-30-made-earlier.md', "date: '2026-12-15'");
    post('guides', '2026-12-25-guide.md', 'title: A guide');
    writeFileSync(join(site, 'blog', 'authors.yml'), 'x: {}\n');

    assert.deepEqual(findScheduledPosts(site, ['blog', 'guides'], new Date('2026-12-18T00:00:00Z')), {
      'blog/2026/12/23/by-name': '2026-12-23T00:00:00.000Z',
      'blog/2026/12/24/custom': '2026-12-24T09:00:00.000Z',
      'guides/2026/12/25/guide': '2026-12-25T00:00:00.000Z',
    });
  } finally {
    rmSync(site, {recursive: true, force: true});
  }
});
