import Home from "./Home";

// Read at REQUEST time (not baked into the build), so the same image works on a laptop,
// in Kubernetes and on Google Cloud: only the environment variable changes.
export const dynamic = "force-dynamic";

export default function Page() {
  return <Home wsBase={process.env.PUBLIC_WS_BASE || ""} />;
}
