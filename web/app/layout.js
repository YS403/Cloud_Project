import "./globals.css";
import { Geist, Geist_Mono } from "next/font/google";
import { TeamNav } from "./agents";
import { NavUser } from "./lib";

// next/font downloads the fonts at build time and serves them from our own origin
// (no request to Google from the reader's browser, no layout shift while they load).
const sans = Geist({ subsets: ["latin"], variable: "--font-sans", display: "swap" });
const mono = Geist_Mono({ subsets: ["latin"], variable: "--font-mono", display: "swap" });

export const metadata = { title: "StoryCloud", description: "Stories written live by a team of AI agents" };

export default function RootLayout({ children }) {
  return (
    <html lang="en" className={`${sans.variable} ${mono.variable}`}>
      <body>
        <header className="navbar">
          <a href="/" className="brand">StoryCloud</a>
          <TeamNav />
          <NavUser />
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
