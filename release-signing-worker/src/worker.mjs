import { DurableObject } from "cloudflare:workers";
import { initialize, reserve } from "./ledger.mjs";

export { default } from "./index.mjs";

export class SigningLedger extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    initialize(ctx.storage.sql);
  }

  async reserve(platform, releaseDigest, descriptorDigest, fresh) {
    return reserve(this.ctx.storage.sql, platform, releaseDigest, descriptorDigest, fresh);
  }
}
