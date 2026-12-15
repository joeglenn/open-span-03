import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "../src/styles/index.css";

import type { Preview } from "@storybook/react-vite";
import { MemoryRouter } from "react-router";

const preview: Preview = {
  initialGlobals: { theme: "dark" },
  globalTypes: {
    theme: {
      description: "Colour theme",
      toolbar: {
        title: "Theme",
        icon: "mirror",
        items: [
          { value: "dark", title: "Dark" },
          { value: "light", title: "Light" },
        ],
        dynamicTitle: true,
      },
    },
  },
  decorators: [
    (Story, context) => {
      document.documentElement.dataset.theme = context.globals.theme === "light" ? "light" : "dark";
      return (
        <MemoryRouter initialEntries={["/live"]}>
          <div className="min-h-dvh bg-surface-0 p-8 text-text">
            <Story />
          </div>
        </MemoryRouter>
      );
    },
  ],
  parameters: {
    layout: "fullscreen",
    controls: { matchers: { color: /(background|color)$/i } },
    a11y: { test: "error" },
  },
};

export default preview;
