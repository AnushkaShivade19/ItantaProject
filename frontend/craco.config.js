// CRACO: Create React App with a few overrides, no eject.
//  * `@` resolves to src/ (e.g. `import "@/index.css"`)
//  * React-hooks lint rules (exhaustive-deps warns; on Vercel CI warnings fail the build)
//  * The dev-server watcher skips folders that never contain source
const path = require("path");

module.exports = {
  eslint: {
    configure: {
      extends: ["plugin:react-hooks/recommended"],
      rules: {
        "react-hooks/rules-of-hooks": "error",
        "react-hooks/exhaustive-deps": "warn",
      },
    },
  },
  webpack: {
    alias: {
      "@": path.resolve(__dirname, "src"),
    },
    configure: (webpackConfig) => {
      webpackConfig.watchOptions = {
        ...webpackConfig.watchOptions,
        ignored: ["**/node_modules/**", "**/.git/**", "**/build/**", "**/coverage/**", "**/public/**"],
      };
      return webpackConfig;
    },
  },
};
