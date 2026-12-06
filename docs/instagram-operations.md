# Instagram投稿の運用手順

対象は「旅の記録」「道具とものづくり」です。記事の編集と保存にはローカルDecap CMSを使います。保存した変更をGitHubの `main` に反映すると、Netlifyの通常の本番公開でInstagram用JPEGも準備されます。

## 運用開始時の設定

GitHubリポジトリの **Settings → Secrets and variables → Actions** を開きます。既存の台帳は初期化済みです。運用再開やトークン差し替えでも初期化は不要です。

| 設定 | 用途 |
|---|---|
| Secret `INSTAGRAM_ACCESS_TOKEN` | `@funky_maguro` 用の統合ログインの無期限SUAT |
| Variable `INSTAGRAM_POSTING_ENABLED` | 本番運用値は `true`。毎時23分に候補を確認。未設定または `false` で停止 |
| Variable `INSTAGRAM_MANUAL_POSTING_ENABLED` | 通常は `false`。承認した個別投稿を実行する間だけ `true` |
| Variable `INSTAGRAM_HEALTHCHECK_ENABLED` | 本番運用値は `true`。毎日05:41 JSTに接続と投稿権限を読み取り確認 |

## 新規記事を自動投稿する

1. ローカルCMSで記事を書き、本文に写真を挿入します。
2. 最初の公開コミットを作る前に **Instagram投稿設定 → Instagramにも投稿する** をオンにします。写真モードを確認し、ローカルCMSで保存します。
3. ローカルプレビューで写真順、キャプション、ハッシュタグを確認します。
4. 通常どおり変更をコミットし、GitHub経由でNetlify本番に公開します。自動運用が承認され、変数が有効な場合は、毎時のワークフローが本番コミットを確認してから、1回の実行につき最大1記事を投稿します。GitHubのスケジュールには遅延があり得ます。

初回登場時にスイッチがオフだった記事や台帳の基準時点ですでに存在した記事は、後からオンにしても自動投稿されません。個別投稿の手順を使ってください。

## 写真の選び方

- **自動選択**ではトップ画像が1枚目になり、本文の候補全体から均等に最大4枚が選ばれます。
- **手動選択**では **Add 写真** から本文に使った既存画像を選び、ドラッグして順番を整えます。トップ画像に続く追加写真は最大4枚です。5行目を作った場合は4行以下に戻すと保存できます。追加写真が0枚なら単写真です。
- 自動選択に切り替えても、手動選択のリストは保存されます。本文外・削除済み・重複の画像は、投稿準備時に保留となります。

## 投稿前のプレビュー

ローカルCMSで保存した記事データが、プレビューを実行する作業コピーの `public/content/site.json` にあることを確認します。隔離CMSを使う場合は、同じ隔離コピーのデータを参照するプレビューを開き直します。

通常の作業コピーでは、リポジトリのルートから次を実行します。制作記事は `journeys` を `making_articles` に変更します。

```powershell
.\.venv\Scripts\python.exe -B scripts/preview_instagram.py journeys tanba-kuromame-ride .audit-work/preview-latest
```

出力先は毎回新しいフォルダーを指定し、生成された `index.html` で写真順、ぼかし背景、キャプション、タグを確認します。投稿用JPEGはすべて1080 × 1080 pxです。中央の写真の縦横比を保ち、周囲が空く場合は同じ写真をぼかした背景で埋めます。本番公開後は [JPEGマニフェスト](https://resonant-fairy-4cc735.netlify.app/instagram-assets/manifest.json) に対象記事の固定IDと予定枚数があることも確認できます。

## 投稿用JPEGの容量管理

通常のNetlify本番ビルドは、公開の投稿台帳を認証なしで1回取得します。固定IDが `published` または `manual` の記事は、そのビルドからInstagram用JPEGの生成と公開マニフェストの対象外になります。未投稿・`pending`・`retryable` は、CMSのスイッチがオンなら生成します。投稿済み記事のスイッチはオンのままで運用でき、専用の追加デプロイは不要です。

取得は最大約3秒で打ち切ります。取得失敗・JSON破損・想定外の形式の場合は、従来どおりオンの記事のJPEGを生成します。マニフェストの `ledger_check` で成否、照合時間、除外した記事数を確認できます。元画像、記事ページ、ローカルプレビュー、投稿台帳の二重投稿防止はこの処理と独立しています。古いデプロイに含まれるJPEGは、そのデプロイの保持期間中は残る場合があります。

## 過去記事を1件だけ投稿する

1. 台帳を確認し、未投稿の記事を選びます。ローカルCMSで対象記事のスイッチをオンにして公開し、本番JPEGと投稿案を確認します。
2. 個別投稿の承認後に `INSTAGRAM_MANUAL_POSTING_ENABLED` を `true` にします。自動投稿は、停止中であればそのまま維持します。
3. [Instagram publishing](https://github.com/funkydog1981-code/ride-and-make/actions/workflows/instagram-publishing.yml) の **Run workflow** を開き、ブランチに `main`、操作に `post`、`article` に固定IDを指定して1回実行します。固定IDは対象記事の `instagram_article_id` です。
4. 完了後すぐに個別投稿の変数を `false` に戻し、Instagramの表示と台帳を確認します。

## 手動投稿済みの記事を登録する

既存のInstagram投稿から **リンクをコピー** し、`https://www.instagram.com/p/投稿ID/` の形式に整えます。Actionsの `record-manual` に固定記事IDと `permalink` を入力します。台帳の状態は `manual` となり、自動投稿候補から除外されます。

## エラーの確認と復旧

1. GitHubの [通知設定](https://github.com/settings/notifications) から **System → Actions** で **On GitHub** または **Email** を選びます。失敗だけを受け取る場合は **Only notify for failed workflows** を選んで保存します。GitHubの通知から該当Runを開き、失敗したステップのログを確認します。
2. HTTPステータスとMetaの数値エラーコードを見ます。認証エラーなら、先に `health` を実行してアカウントと権限を確認します。写真の検証エラーなら、本文と選択内容を修正して公開済みJPEGを確認します。
3. 投稿台帳が `pending` の場合は、同じ記事を再実行せず `reconcile` に固定IDを入力します。Metaが公開済みを返せば台帳を `published` に更新します。失敗・有効期限切れが確認されると、明示的な個別投稿でのみ再試行できる状態になります。確認できない場合は `pending` のままです。

## 自動投稿を一時停止する

リポジトリ変数 `INSTAGRAM_POSTING_ENABLED` を `false` にします。個別投稿も止める場合は `INSTAGRAM_MANUAL_POSTING_ENABLED` も `false` にします。すでに進行しているRunは、変数の変更後も完了する可能性があるためActionsと台帳を確認します。再開時は台帳を維持したまま、承認後に該当する変数を戻します。

## トークンが失効した場合

1. 自動投稿・個別投稿を停止し、Metaのアプリとビジネスポートフォリオで対象アカウントの割当を確認します。
2. 同じ統合ログイン構成でトークンを再発行し、`instagram_basic` と `instagram_content_publish` が付いていることを確認します。
3. GitHub Actions Secretの `INSTAGRAM_ACCESS_TOKEN` をご自身で差し替えます。トークンをチャット、コミット、スクリーンショット、ログに残さないでください。
4. `health` に成功してから保留中の記事を確認します。投稿を再開する前に、必要な保留分を `reconcile` で照合します。
