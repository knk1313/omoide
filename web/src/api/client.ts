import type { Job, JobKind, LauncherStatus, PanelClip, Project, ShareExpiry, Speed, StorageFolders, StorageStatus, Video } from "./types";

/** API がエラーを返した。status で場面を見分け、detail をそのまま利用者に見せてよい。 */
export class ApiError extends Error {
    readonly status: number;

    constructor(status: number, detail: string) {
        super(detail);
        this.name = "ApiError";
        this.status = status;
    }

    /** ログインが要る（401）。ログイン画面へ移る。 */
    get needsLogin(): boolean {
        return this.status === 401;
    }

    /** 共有の期限が切れた（410）。Mac で serve を起動し直すまで、この端末からはもう使えない。 */
    get shareClosed(): boolean {
        return this.status === 410;
    }
}

const NETWORK_ERROR = "Macにつながりません。Macと同じWi-Fiに接続しているか、Macでサーバーが動いているかを確かめてください";

/**
 * 動画を送り、解析のジョブを返す。fetch では送った量が分からないので、XMLHttpRequest で進み具合（0〜1）を知らせる。
 */
export function uploadVideo(file: File, onProgress: (sent: number) => void): Promise<Job> {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/videos");
        // 日本語などを含む名前も送れるよう、URL エンコードする
        xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
        xhr.upload.onprogress = (e) => {
            if (e.lengthComputable) onProgress(e.loaded / e.total);
        };
        xhr.onload = () => {
            let body: unknown = null;
            try {
                body = JSON.parse(xhr.responseText);
            } catch {
                // JSON でない応答は、下で文言を付ける
            }
            if (xhr.status >= 200 && xhr.status < 300) {
                resolve(body as Job);
                return;
            }
            const detail =
                body && typeof body === "object" && "detail" in body && typeof body.detail === "string"
                    ? body.detail
                    : `エラーが発生しました（${xhr.status}）`;
            reject(new ApiError(xhr.status, detail));
        };
        xhr.onerror = () => reject(new ApiError(0, NETWORK_ERROR));
        xhr.send(file);
    });
}

/** API の要求を打ち切るまでの時間。Mac がスリープした直後は、応答が返らないまま待たされるため。 */
export const requestTimeout = { ms: 15_000 };

async function request<T>(method: string, path: string, body?: unknown, timeoutMs: number | null = requestTimeout.ms): Promise<T> {
    let response: Response;
    const controller = new AbortController();
    const timer = timeoutMs === null ? undefined : setTimeout(() => controller.abort(), timeoutMs);
    try {
        response = await fetch(path, {
            method,
            // Cookie（入場用とセッション）は同じオリジンなので自動で付く
            credentials: "same-origin",
            headers: body === undefined ? undefined : { "Content-Type": "application/json" },
            body: body === undefined ? undefined : JSON.stringify(body),
            signal: controller.signal,
        });
    } catch {
        // 打ち切った場合も、つながらない場合と同じに扱う
        throw new ApiError(0, NETWORK_ERROR);
    } finally {
        clearTimeout(timer);
    }
    if (!response.ok) {
        throw new ApiError(response.status, await errorDetail(response));
    }
    return (await response.json()) as T;
}

async function errorDetail(response: Response): Promise<string> {
    try {
        const data: unknown = await response.json();
        if (data && typeof data === "object" && "detail" in data && typeof data.detail === "string") {
            return data.detail;
        }
    } catch {
        // JSON でない応答（プロキシのエラーページなど）は、下の文言にする
    }
    return `エラーが発生しました（${response.status}）`;
}

export const api = {
    /** ログインしていれば成功し、していなければ 401（共有 URL を開いていなければ 404）。 */
    health: () => request<{ status: "ok" }>("GET", "/api/health"),
    login: (password: string) => request<{ status: "ok" }>("POST", "/api/session/login", { password }),
    logout: () => request<{ status: "ok" }>("POST", "/api/session/logout"),
    project: () => request<Project>("GET", "/api/project"),
    clips: () => request<PanelClip[]>("GET", "/api/clips"),
    setSelected: (id: string, selected: boolean) =>
        // ID の「/」は API のパスの区切りとしてそのまま渡す（docs/api.md）
        request<PanelClip>("PATCH", `/api/clips/${id.split("/").map(encodeURIComponent).join("/")}`, { selected }),
    /** まとめて採用・除外する。panel でユーザーを絞り、only なら対象以外を除外する。 */
    selectAll: (selected: boolean, options: { panel?: number; only?: boolean } = {}) =>
        request<Project>("POST", "/api/clips/select-all", { selected, ...options }),
    setSpeed: (speed: Speed) => request<Project>("PATCH", "/api/settings", { speed }),
    /** 取り込んだ動画を消す。元の動画ファイルと、そこから作ったものも Mac から消える。 */
    deleteVideo: (name: string) => request<Project>("DELETE", `/api/videos/${encodeURIComponent(name)}`),
    setVideoDate: (name: string, date: string | null) =>
        request<Video>("PATCH", `/api/videos/${encodeURIComponent(name)}`, { date }),
    startJob: (kind: Exclude<JobKind, "analyze">) => request<Job>("POST", kind === "preview" ? "/api/preview" : "/api/export"),
    job: (id: string) => request<Job>("GET", `/api/jobs/${encodeURIComponent(id)}`),
    clearTemporary: () => request<{ status: "ok" }>("DELETE", "/api/temporary"),
    storage: () => request<StorageStatus>("GET", "/api/storage"),
    /** 保存先を変える。すぐには移さず、次に起動したときに移す。 */
    setStorage: (folders: StorageFolders) => request<StorageStatus>("PUT", "/api/storage", folders),
    cancelStorageChange: () => request<StorageStatus>("DELETE", "/api/storage/pending"),
    /** 取り込んだ動画・完成版・作業用ファイルをすべて消す。 */
    clearData: () => request<Project>("DELETE", "/api/data"),
};

/** Mac のブラウザーの「始める」画面（launcher）の API。Mac の中だけで開く画面から使う。 */
export const launcherApi = {
    status: () => request<LauncherStatus>("GET", "/launcher/api/status"),
    /** 入力フォルダの動画をすべて読み取ってから応える。初めての動画が多いと何分もかかるので、時間では打ち切らない。 */
    start: (password: string, expires: ShareExpiry) =>
        request<LauncherStatus>("POST", "/launcher/api/start", { password, expires }, null),
    stop: () => request<LauncherStatus>("POST", "/launcher/api/stop"),
    quit: () => request<{ status: "ok" }>("POST", "/launcher/api/quit"),
    /** 共有の URL の QR コード（SVG）。共有を始めるたびに変わるので、URL を付けて読み直させる。 */
    qrUrl: (url: string) => `/launcher/api/qr.svg?for=${encodeURIComponent(url)}`,
};
