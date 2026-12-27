import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, ApiError } from "@/api/client";

/**
 * この端末の状態。
 * - checking：サーバーに確かめている
 * - ready：ログイン済み
 * - login：パスワードの入力が要る
 * - no-share：共有 URL（QR コード）を開いていない
 * - expired：共有の期限が切れた
 * - offline：Mac につながらない
 */
export type SessionStatus = "checking" | "ready" | "login" | "no-share" | "expired" | "offline";

type SessionValue = {
    status: SessionStatus;
    /** ログインに成功したときに呼ぶ。 */
    loggedIn: () => void;
    /**
     * API のエラーを渡すと、ログイン切れ・期限切れ・接続切れ・共有の始め直しなら状態を切り替えて true を返す。
     * true のときは画面の切り替えに任せ、呼び出し側でエラーを表示しなくてよい。
     */
    handleError: (error: unknown) => boolean;
};

const SessionContext = createContext<SessionValue | null>(null);

export function useSession(): SessionValue {
    const value = useContext(SessionContext);
    if (!value) throw new Error("useSessionはSessionProviderの内側で使ってください");
    return value;
}

/**
 * 今の共有の入場用の Cookie が無い端末に、サーバーがどのパスにも返す 404 の文言。Mac で共有を始め直すと、開いたままの画面にも返る。
 * 消えた動画やパネルの 404 は、日本語の文言（「動画がありません」など）なので見分けられる。
 */
const GATE_CLOSED = "Not Found";

function statusOf(error: unknown): SessionStatus | null {
    if (!(error instanceof ApiError)) return null;
    if (error.status === 0) return "offline";
    if (error.status === 401) return "login";
    if (error.status === 410) return "expired";
    if (error.status === 404 && error.message === GATE_CLOSED) return "no-share";
    return null;
}

export function SessionProvider({ children }: { children: ReactNode }) {
    const [status, setStatus] = useState<SessionStatus>("checking");

    useEffect(() => {
        let active = true;
        api.health()
            .then(() => active && setStatus("ready"))
            .catch((error: unknown) => {
                if (!active) return;
                // この確認は、入場用の Cookie があれば 404 にならないので、文言に関係なく見分けてよい
                setStatus(error instanceof ApiError && error.status === 404 ? "no-share" : (statusOf(error) ?? "offline"));
            });
        return () => {
            active = false;
        };
    }, []);

    const loggedIn = useCallback(() => setStatus("ready"), []);
    const handleError = useCallback((error: unknown) => {
        const next = statusOf(error);
        if (next === null) return false;
        setStatus(next);
        return true;
    }, []);

    const value = useMemo(() => ({ status, loggedIn, handleError }), [status, loggedIn, handleError]);
    return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}
