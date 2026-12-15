// Each object owns one version. Only the three platform IDs and digests persist.
export function initialize(sql) {
  sql.exec(`CREATE TABLE IF NOT EXISTS signatures (
    platform TEXT PRIMARY KEY,
    release_digest TEXT NOT NULL,
    descriptor_digest TEXT NOT NULL
  )`);
}

// Synchronous SQL keeps the check and insert in the same input gate.
// Retries must match the entire original descriptor, including the key ID.
export function reserve(sql, platform, releaseDigest, descriptorDigest, fresh) {
  const [existing] = sql.exec(
    "SELECT descriptor_digest FROM signatures WHERE platform = ?", platform,
  ).toArray();
  if (existing) return existing.descriptor_digest === descriptorDigest ? 200 : 409;
  if (!fresh) return 400;
  const inserted = sql.exec(
    `INSERT INTO signatures (platform, release_digest, descriptor_digest)
     SELECT ?, ?, ? WHERE NOT EXISTS (
       SELECT 1 FROM signatures WHERE release_digest <> ?
     ) RETURNING platform`,
    platform, releaseDigest, descriptorDigest, releaseDigest,
  ).toArray();
  return inserted.length === 1 ? 200 : 409;
}
