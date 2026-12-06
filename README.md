# 走って、つくって。CMS対応版

## 含まれるもの
- 現在のデザイン・画像・動画を維持したサイト
- `/admin/` のDecap CMS管理画面
- `public/content/site.json` でトップページ、道具とものづくり、愛車と装備、このサイトについて、旅の記録を管理
- GitHub `funkydog1981-code/ride-and-make` の `main` ブランチとNetlifyの自動デプロイ

## Netlify公開
ソースは `public`、公開ディレクトリは `_site` です。`python3 -B scripts/build_seo.py` でCMSデータから記事HTML・共有設定・サイトマップを生成します。詳細は [SEOの生成と確認](scripts/SEO_README.md) を参照してください。設定変更だけでは公開されません。

## CMSログインの初期設定（GitHub OAuth）
1. GitHubでOAuth Appを作成し、Authorization callback URLを `https://api.netlify.com/auth/done` に設定します。
2. Netlifyの対象サイトでProject configuration内のAccess / OAuth provider設定を開き、GitHub Client IDとClient Secretを登録して有効化します。名称はNetlifyのUIにより多少異なる場合があります。
3. `/admin/` にアクセスし、GitHubアカウントでログインします。リポジトリへの書き込み権限が必要です。
4. CMS設定は `public/admin/config.yml`。リポジトリは `funkydog1981-code/ride-and-make`、ブランチは `main` です。

## コンテンツ
管理画面は `public/content/site.json` を編集します。画像はCMSから `public/assets/uploads/` に保存されます。記事本文はMarkdown対応です。既存の別府記事は元の動画・表・写真の配置を保持するためHTMLを一部含んでおり、本文を編集する際はHTMLタグを誤って削除しないよう注意してください。

### 記事の写真を一括で登録する

1. 素材フォルダーに原本を残し、写真を `public/assets/uploads/` にまとめてコピーします。同名ファイルの置き換えは選ばず、名前の衝突を確認してください。
2. ローカルCMSで編集し、本文には `![説明](/assets/uploads/ファイル名.JPG)` を使用します。URL中の空白は `%20` にし、ファイル名と拡張子の大小文字は実ファイルどおりに記述します。
3. 保存後に `prepare-article-images.cmd` を実行します。記事が参照する新規画像だけを抽出し、非公開メタデータの除去・再検査をしてからGitに登録します。画像の登録漏れだけを確認する場合は `python -B scripts/prepare_article_images.py` を使用します。
4. Gitで対象画像とCMSの記事データを確認してコミットします。画像の準備コマンドがステージするのは新規画像だけです。意図して既存画像を差し替える場合は、現在の参照を確認し、新しいファイル名で追加する方法を使えます。

本番相当の事前確認には `python -B scripts/build_seo.py` を使います。本文画像のパス、Markdown変換後の画像、最適化後の配信パスを検査し、不足があれば停止します。HTMLコメント内の未採用候補は対象外です。

## 注意
このCMS対応版はテストサイトに先に反映してください。管理画面のOAuth設定が完了するまで `/admin/` のログインは利用できません。
