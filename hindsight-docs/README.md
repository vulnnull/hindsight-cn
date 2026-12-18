# Website

This website is built using [Docusaurus](https://docusaurus.io/), a modern static website generator.

## Installation

```bash
npm install
```

## Local Development

```bash
npm start
```

This command starts a local development server and opens up a browser window. Most changes are reflected live without having to restart the server.

## Build

```bash
npm run build
```

This command generates static content into the `build` directory and can be served using any static contents hosting service.

## Scheduling a blog post

Give the post a future `date:` in its front matter (`2026-12-23`, or `2026-12-23T09:00:00Z` for a
time of day) and merge it whenever you like. Until that date it is left out of the blog list, the tag
pages, the newer/older links and search; the page itself already works for anyone with its link.
It shows up in the lists at its date with no rebuild, and in search after the next deploy.
`npm start` and Vercel previews show every post, so you can review it first.
See `scripts/scheduled-posts.mjs`.

## Deployment

Using SSH:

```bash
USE_SSH=true npm run deploy
```

Not using SSH:

```bash
GIT_USER=<Your GitHub username> npm run deploy
```

If you are using GitHub pages for hosting, this command is a convenient way to build the website and push to the `gh-pages` branch.
