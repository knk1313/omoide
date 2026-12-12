# 配布の方法

omoideは、当面knk1313が自分のMacで使う。Macでは手元でビルドしたアプリを使い、GitHub ReleasesにはOSごとの単体アプリのzipを今までどおり置く。Appleの確認（公証）は受けない。

## 決めたこと

- 自分のMacでは、READMEの「単体アプリを作る」の手順に沿ってビルドし、「アプリケーション」フォルダへ入れて使う
- Releasesのzip（PyInstallerで作る単体アプリ）は、#16で決めたとおり、タグのpushで作り続ける
- 公証は受けない。Apple Developer Programの年会費（99米ドル）がかかり、自分で使うだけなら要らないため
- Homebrew、DMG、Mac App Storeでは配らない

手元でビルドしたアプリには、ダウンロードしたファイルに付く印（隔離の属性）が付かない。そのため、Releasesのzipで要るターミナルの`xattr`の手順なしで開ける。

## 方法の比較

利用者がMacで開くまでの手順と、費用で比べた。

| 方法 | Macで開くまでの手順 | 費用 | 判断 |
| --- | --- | --- | --- |
| 手元でビルド | READMEの手順でビルドし、「アプリケーション」へ入れる | 0円 | 自分のMacで使う |
| Releasesのzip | ダウンロードし、展開し、ターミナルで`xattr`の1行を実行する | 0円 | 続ける |
| zip＋公証 | ダウンロードし、展開し、確認の画面で「開く」を押す | 年会費（99米ドル） | 今は見送る |
| Homebrewの自分のタップ | Homebrewを入れ、タップを信頼してからインストールする | 0円 | 見送る |
| DMG | ダウンロードし、アプリを「アプリケーション」へドラッグする | 0円 | 見送る |
| Mac App Store | ストアからインストールする | 年会費と審査 | 見送る |

Homebrewを見送る理由は二つある。一つ目は、未署名のアプリでは開けない問題を解決できないことである。Homebrewは5.0.0で、ダウンロードしたアプリに付く隔離の印を外すオプション（`--no-quarantine`）を非推奨にした。二つ目は、手順が増えることである。6.0.0からは、公式でないタップ（個人が公開するHomebrewの配布元）を使う前に、信頼の手順を踏む必要がある。

DMGは見た目が整うだけで、公証を受けないかぎり開けない問題は残る。Mac App Storeは、アプリの動ける範囲を限る仕組み（サンドボックス）に合わせる作り直しと審査が要り、手間に見合わない。

ほかの人に配ることになったら、公証を受ける案を考え直す。公証には、Developer ID（App Store以外で配るアプリに使う、Appleの署名の証明書）での署名と、Hardened Runtime（実行時の保護）が要る。

## 出典

- [Notarizing macOS software before distribution](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution)（Apple）
- [Homebrew 5.0.0](https://brew.sh/2025/11/12/homebrew-5.0.0)（Homebrew）
- [Homebrew 6.0.0](https://brew.sh/2026/06/11/homebrew-6.0.0/)（Homebrew）
- [Tap Trust](https://docs.brew.sh/Tap-Trust)（Homebrew）
