import { cookies } from "next/headers";
import LoginContent from "@/components/LoginContent";
import { AUTH_COOKIES, parseLoginNotice } from "@/lib/authState";

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ notice?: string }> }) {
  const cookieStore = await cookies();
  const query = await searchParams;
  const notice = parseLoginNotice(query.notice ?? cookieStore.get(AUTH_COOKIES.loginNotice)?.value);
  return <LoginContent notice={notice} />;
}
