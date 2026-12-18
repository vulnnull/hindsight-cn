import React, {type ReactNode} from 'react';
import clsx from 'clsx';
import {HtmlClassNameProvider, ThemeClassNames} from '@docusaurus/theme-common';
import {BlogPostProvider, useBlogPost} from '@docusaurus/plugin-content-blog/client';
import BlogLayout from '@theme/BlogLayout';
import BlogPostItem from '@theme/BlogPostItem';
import BlogPostPaginator from '@theme/BlogPostPaginator';
import BlogPostPageMetadata from '@theme/BlogPostPage/Metadata';
import BlogPostPageStructuredData from '@theme/BlogPostPage/StructuredData';
import TOC from '@theme/TOC';
import ContentVisibility from '@theme/ContentVisibility';
import type {Props} from '@theme/BlogPostPage';
import type {BlogSidebar} from '@docusaurus/plugin-content-blog';
import {useIsPublished} from '@site/src/lib/use-is-published';

// Same as the upstream page, except the contents list ignores
// `hide_table_of_contents`: our BlogLayout shows it in the left rail, and most
// posts carry that flag from when the default right-hand TOC was unwanted.
function BlogPostPageContent({sidebar, children}: {sidebar: BlogSidebar; children: ReactNode}): ReactNode {
  const {metadata, toc} = useBlogPost();
  const {frontMatter} = metadata;
  // A link to a scheduled post that isn't out yet would announce it early.
  const isPublished = useIsPublished();
  const nextItem = metadata.nextItem && isPublished(metadata.nextItem.permalink) ? metadata.nextItem : undefined;
  const prevItem = metadata.prevItem && isPublished(metadata.prevItem.permalink) ? metadata.prevItem : undefined;
  return (
    <BlogLayout
      sidebar={sidebar}
      toc={
        toc.length > 0 ? (
          <TOC toc={toc} minHeadingLevel={frontMatter.toc_min_heading_level} maxHeadingLevel={frontMatter.toc_max_heading_level} />
        ) : undefined
      }>
      <ContentVisibility metadata={metadata} />
      <BlogPostItem>{children}</BlogPostItem>
      {(nextItem || prevItem) && <BlogPostPaginator nextItem={nextItem} prevItem={prevItem} />}
    </BlogLayout>
  );
}

export default function BlogPostPage(props: Props): ReactNode {
  const BlogPostContent = props.content;
  return (
    <BlogPostProvider content={props.content} isBlogPostPage>
      <HtmlClassNameProvider className={clsx(ThemeClassNames.wrapper.blogPages, ThemeClassNames.page.blogPostPage)}>
        <BlogPostPageMetadata />
        <BlogPostPageStructuredData />
        <BlogPostPageContent sidebar={props.sidebar}>
          <BlogPostContent />
        </BlogPostPageContent>
      </HtmlClassNameProvider>
    </BlogPostProvider>
  );
}
