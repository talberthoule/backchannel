import { createContext, createElement, useContext, type ReactNode } from "react";
import { useDesktopUpdate } from "./useDesktopUpdate";
import type { DesktopUpdateController } from "../types";

const UpdateContext = createContext<DesktopUpdateController | null>(null);

export function AppUpdateProvider({ children }: { children: ReactNode }) {
  const update = useDesktopUpdate();
  return createElement(UpdateContext.Provider, { value: update }, children);
}

export function useAppUpdates() {
  const update = useContext(UpdateContext);
  if (!update) throw new Error("AppUpdateProvider is missing");
  return update;
}
