import React, {type ReactNode} from 'react';
import Layout from '@theme/Layout';
import type {Props} from '@theme/BlogLayout';
import styles from './styles.module.css';
import {useSignupUrl} from '@site/src/components/useSignupUrl';

// Blog posts get a sticky contents list on the left, and the Cloud CTA plus a
// "Back to top" button on the right. List pages (no toc) keep the centred column.
// eslint-disable-next-line @typescript-eslint/no-unused-vars
export default function BlogLayout({sidebar: _sidebar, toc, children, ...layoutProps}: Props): ReactNode {
  const signupUrl = useSignupUrl();
  if (!toc) {
    return (
      <Layout {...layoutProps}>
        <div className="container margin-vert--lg">
          <div className="row">
            <main className="col col--8 col--offset-2">{children}</main>
          </div>
        </div>
      </Layout>
    );
  }
  return (
    <Layout {...layoutProps}>
      <div className={`container margin-vert--lg ${styles.wide}`}>
        <div className="row">
          <aside className={`col ${styles.rail} ${styles.left}`}>
            <div className={styles.sticky}>
              <div className={styles.railTitle}>On this page</div>
              {toc}
            </div>
          </aside>
          <main className={`col ${styles.main}`}>{children}</main>
          <aside className={`col ${styles.rail} ${styles.right}`}>
            <div className={styles.sticky}>
              <div className={styles.cta}>
                <div className={styles.ctaTitle}>Try Hindsight Cloud</div>
                <p>Long-term memory for your agents, fully managed. Sign up with GitHub and get $5 of free credit.</p>
                <a className="button button--primary button--sm" href={signupUrl} target="_blank" rel="noopener noreferrer">
                  Start free →
                </a>
              </div>
            </div>
            <div className={styles.stickyBottom}>
              <button type="button" className={styles.backToTop} onClick={() => window.scrollTo({top: 0, behavior: 'smooth'})}>
                Back to top ↑
              </button>
            </div>
          </aside>
        </div>
      </div>
    </Layout>
  );
}
