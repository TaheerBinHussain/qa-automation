"use client";
import { createContext, useContext } from "react";

export type Project = { id: string; name: string; description: string; mode: string; settings: Record<string, any>; retention_days: number | null; archived: boolean };
export const ProjectCtx = createContext<{ project: Project; reload: () => void }>(null as any);
export const useProject = () => useContext(ProjectCtx);
