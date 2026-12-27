"use client";

import { WorkspaceShell } from "@/components/workspace/WorkspaceShell";
import { WorkspaceProvider } from "@/lib/workspace/workspaceStore";

export default function HomePage() {
  return (
    <WorkspaceProvider>
      <WorkspaceShell />
    </WorkspaceProvider>
  );
}
