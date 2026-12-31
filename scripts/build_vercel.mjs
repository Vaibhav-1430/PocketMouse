import fs from "node:fs";
import path from "node:path";

const relayUrl = (process.env.POCKETMOUSE_RELAY_URL || "").trim().replace(/\/+$/, "");
const outDir = fs.existsSync("frontend") ? "frontend" : ".";
const outPath = path.resolve(outDir, "config.js");

const content = `// Auto-generated during Vercel build
window.POCKETMOUSE_CONFIG = {
  RELAY_URL: ${JSON.stringify(relayUrl)},
};
`;

fs.writeFileSync(outPath, content, "utf8");
console.log(`PocketMouse frontend config written to ${outPath} (RELAY_URL=${relayUrl || "<unset>"})`);
