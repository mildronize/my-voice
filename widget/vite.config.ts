import { defineConfig } from "vite";

// One ES module, served by my-voice at /widget/my-voice.js.
export default defineConfig({
  build: {
    outDir: "../src/my_voice/static",
    emptyOutDir: true,
    lib: { entry: "src/index.ts", formats: ["es"], fileName: () => "my-voice.js" },
  },
});
