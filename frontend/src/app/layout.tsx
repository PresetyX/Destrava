import type { Metadata, Viewport } from "next";
import { Inter, JetBrains_Mono, Sora } from "next/font/google";
import type { ReactNode } from "react";
import { Providers } from "@/components/providers";
import "./globals.css";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });
const sora = Sora({ subsets: ["latin"], variable: "--font-sora", display: "swap" });
const jetbrains = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-jetbrains",
  display: "swap",
});

export const metadata: Metadata = {
  title: {
    default: "Destrava · Pare de adiar, destrave seus projetos",
    template: "%s · Destrava",
  },
  description:
    "O Destrava combate a procrastinação: agentes de IA dividem seus projetos em etapas e as encaixam nos horários livres do seu Google Agenda, sempre com a sua confirmação.",
};

export const viewport: Viewport = {
  themeColor: "#282a36",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    // suppressHydrationWarning: browser extensions inject attributes into <html> before React loads.
    <html
      lang="pt-BR"
      className={`${inter.variable} ${sora.variable} ${jetbrains.variable}`}
      suppressHydrationWarning
    >
      <body>
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
