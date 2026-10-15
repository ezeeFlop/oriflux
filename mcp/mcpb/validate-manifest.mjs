import { readFileSync } from "node:fs";
import Ajv from "ajv";
import addFormats from "ajv-formats";
const read = name => JSON.parse(readFileSync(new URL(name, import.meta.url), "utf8"));
const ajv = new Ajv({ allErrors: true, strict: false });
addFormats(ajv);
const validate = ajv.compile(read("manifest-v0.3.schema.json"));
if (!validate(read("manifest.json"))) throw new Error(JSON.stringify(validate.errors));
console.log("MCPB manifest validates against the official v0.3 schema.");
