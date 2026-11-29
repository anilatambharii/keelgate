import type { ReactNode } from "react";
import { Shell } from "@/components/shell";
import { demoRunner } from "@/lib/config";
import { requireMe } from "@/lib/server";

export default async function AppLayout({ children }: { children: ReactNode }) {
  const me = await requireMe();
  return (
    <Shell me={me} demoEnabled={demoRunner() !== null}>
      {children}
    </Shell>
  );
}
