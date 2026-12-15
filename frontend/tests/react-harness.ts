// Let Vite resolve one React instance for fixture entries and real components.
// Direct imports from .vite/deps can load a second copy after dependency updates.
export { default as React } from "react";
export { default as ReactDOM } from "react-dom/client";
