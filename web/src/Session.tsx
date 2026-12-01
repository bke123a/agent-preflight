import { useQuery } from "@tanstack/react-query";
import { UserManager } from "oidc-client-ts";
import { useEffect, useState } from "react";
import { api, setAccessToken } from "./api";
import { App } from "./App";

export function Session() {
  const config = useQuery({ queryKey: ["auth"], queryFn: api.authConfig });
  const settings = config.data;
  const [manager, setManager] = useState<UserManager | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!settings?.enabled || !settings.client_id) return;
    const redirect = window.location.origin + "/auth/callback";
    const client = new UserManager({
      authority: settings.issuer,
      client_id: settings.client_id,
      redirect_uri: redirect,
      response_type: "code",
      scope: settings.scope,
      automaticSilentRenew: false,
      loadUserInfo: false,
    });
    let active = true;
    const expire = () => { setAccessToken(""); if (active) setReady(false); };
    client.events.addAccessTokenExpired(expire);
    async function restore() {
      try {
        const callback = window.location.pathname === "/auth/callback";
        const user = callback ? await client.signinRedirectCallback() : await client.getUser();
        if (callback) window.history.replaceState(null, "", "/");
        if (active && user && !user.expired) {
          setAccessToken(user.access_token);
          setReady(true);
        }
      } catch {
        if (active) setError("登录失败，请重新登录。");
      } finally {
        if (active) setManager(client);
      }
    }
    void restore();
    return () => { active = false; client.events.removeAccessTokenExpired(expire); };
  }, [settings]);

  if (settings && (!settings.enabled || ready)) {
    return <App incidentReviews={settings.incident_reviews} signOut={manager ? async () => {
      await manager.removeUser();
      setAccessToken("");
      window.location.assign("/");
    } : undefined} />;
  }
  return <main className="workspace">
    <section className="panel audit-panel">
      <h1>Agent Preflight</h1>
      {config.isError && <p role="alert">无法读取工作台登录配置。</p>}
      {settings?.enabled && !settings.client_id && <p role="alert">工作台缺少 OIDC 客户端配置。</p>}
      {error && <p role="alert">{error}</p>}
      {manager ? <button className="button primary" onClick={() => {
        void manager.signinRedirect().catch(() => setError("无法打开身份服务。"));
      }}>登录工作台</button> : config.isPending || settings?.client_id ? <p>正在读取会话…</p> : null}
    </section>
  </main>;
}
