/**
 * oh-my-openagent's extension entrypoint (`omo` 5.x, npm `omo-ai`).
 *
 * omo runs on senpi, a fork of pi, and loads extensions exactly as pi does — from the `extensions`
 * array of its own `~/.omo/agent/settings.json` — so the whole adapter is pi's
 * (src/harness/pi-extension.ts). It is a separate bundle only so it reports "omo": that selects the
 * `harnesses.omo` config section, feeds `{harness}` bank templating and is stamped on every
 * document it retains (#5912). Loading dist/pi.js here works too, but files everything under pi.
 */
import { createPiExtension, type ExtensionFactory } from "./harness/pi-extension";

const extension: ExtensionFactory = createPiExtension("omo");

export { extension };
export default extension;
