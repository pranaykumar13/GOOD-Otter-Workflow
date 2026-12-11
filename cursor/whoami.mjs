import { getIdentity } from "./identity.js";

const chunks = [];
for await (const chunk of process.stdin) {
  chunks.push(chunk);
}
const raw = Buffer.concat(chunks).toString("utf8").trim();
const headers = raw === "" ? {} : JSON.parse(raw);
const identity = await getIdentity({ headers });
process.stdout.write(
  JSON.stringify({
    verified: identity.verified === true,
    reason: typeof identity.reason === "string" ? identity.reason : null,
    kind: typeof identity.kind === "string" ? identity.kind : null,
    stage: identity.stage === "preview" ? "preview" : identity.verified === true ? "production" : null,
  }),
);
