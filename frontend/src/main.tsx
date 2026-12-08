import React from "react";
import { createRoot } from "react-dom/client";
import "./styles.css";
import App from "./App";
import GuestPage from "./GuestPage";

const path = window.location.pathname;
const guest = path.match(/^\/guest\/(.+)$/);

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>{guest ? <GuestPage token={guest[1]} /> : <App />}</React.StrictMode>,
);
