import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";
import "./analysis-panel.css";
import "maplibre-gl/dist/maplibre-gl.css";
createRoot(document.getElementById("root")!).render(<App />);
