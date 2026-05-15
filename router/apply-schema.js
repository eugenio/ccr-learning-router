// router/apply-schema.js
// Standalone helper invoked by both install.sh and install.ps1.
// Usage: node apply-schema.js <db-path> <schema-sql-path>
//
// Lives in router/ (next to node_modules) so require('better-sqlite3')
// resolves regardless of the caller's CWD. Node's module resolution starts
// from __dirname, not process.cwd().

const Database = require("better-sqlite3");
const fs = require("fs");
const path = require("path");

const [dbPath, schemaPath] = process.argv.slice(2);

if (!dbPath || !schemaPath) {
  console.error("usage: node apply-schema.js <db-path> <schema-sql-path>");
  process.exit(2);
}
if (!fs.existsSync(schemaPath)) {
  console.error(`schema file not found: ${schemaPath}`);
  process.exit(2);
}

fs.mkdirSync(path.dirname(dbPath), { recursive: true });

const db = new Database(dbPath);
try {
  db.pragma("journal_mode = WAL");
  db.pragma("synchronous = NORMAL");
  db.exec(fs.readFileSync(schemaPath, "utf8"));
  console.log(`applied schema to ${dbPath}`);
} finally {
  db.close();
}
