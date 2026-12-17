/**
 * Amp's plugin entrypoint (`amp`, npm `@sourcegraph/amp`).
 *
 * Amp runs the `.ts` files in `~/.config/amp/plugins/` with Bun and calls each one's default
 * export. The installer writes one there that re-exports this bundle; the whole adapter lives in
 * src/harness/amp-plugin.ts. Amp has no hooks system, which is why it is a plugin harness.
 *
 * The harness it reports ("amp") selects the `harnesses.amp` config section and feeds `{harness}`
 * bank templating.
 */
import { createAmpPlugin } from "./harness/amp-plugin";

const plugin = createAmpPlugin("amp");

export { plugin };
export default plugin;
