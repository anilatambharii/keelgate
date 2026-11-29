import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { DemoPage } from "@/components/demo-page";
import { demoRunner } from "@/lib/config";

export const metadata: Metadata = { title: "Demo" };
export const dynamic = "force-dynamic";

export default function Page() {
  if (!demoRunner()) notFound();
  return <DemoPage />;
}
