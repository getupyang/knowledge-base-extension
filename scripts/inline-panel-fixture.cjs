// These suites exercise DOM selection and in-page fallback behavior.
// Only change the disposable extension copy. test-reader-sidebar.js runs
// the packaged extension with Chrome's actual tab-specific side panel.
module.exports = function useInlinePanel(extensionDir) {
  const fs = require("node:fs");
  const file = require("node:path").join(extensionDir, "manifest.json");
  const manifest = JSON.parse(fs.readFileSync(file, "utf8"));
  manifest.permissions = manifest.permissions.filter(p => p !== "sidePanel");
  fs.writeFileSync(file, JSON.stringify(manifest));
};
