import Story from "./Story";

export const dynamic = "force-dynamic"; // read PUBLIC_WS_BASE at request time (see app/page.js)

export default async function Page({ params }) {
  const { id } = await params;
  return <Story id={id} wsBase={process.env.PUBLIC_WS_BASE || ""} />;
}
