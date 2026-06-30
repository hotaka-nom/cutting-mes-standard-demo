# iPhone QR読取用 HTTPS 構成

## なぜ必要か

iPhoneのSafariは、社内LANの`http://192.168.1.100:8000`のようなHTTP接続ではカメラAPIを許可しません。QR読取は`getUserMedia()`を利用するため、HTTPS接続が必要です。

HTTPのままでも、QR値の手入力と工番・機械の選択式登録は利用できます。カメラ読取を使う端末だけHTTPSに切り替えます。

## 推奨構成: Caddy + Docker

このプロジェクトには`Caddyfile`、`Dockerfile`、`docker-compose.https.yml`を追加しています。CaddyがHTTPSを受け、FastAPIへ転送します。

1. サーバーPCにDocker Desktopをインストールします。
2. `Caddyfile`の`https://192.168.1.100`を、固定IPまたは社内DNS名に合わせます。
3. プロジェクトフォルダで次を実行します。

```powershell
docker compose -f docker-compose.https.yml up -d --build
```

4. iPhoneから`https://192.168.1.100/`を開きます。ポート443を使うため`:8000`は付けません。

`tls internal`は社内用の自己署名CAを使います。iPhoneが「信頼されていない証明書」と表示する間はカメラを利用できません。Caddyの社内CA証明書をiPhoneへ配布し、iOSの「設定 > 一般 > 情報 > 証明書信頼設定」で完全な信頼を有効にしてください。

## 本番向けの選択肢

- 社内PKIがある場合: 社内CAで`mes.example.local`等の証明書を発行し、Caddyfileで`tls 証明書 キー`を指定します。
- 社内DNSが使える場合: 固定IPではなく`https://mes.社内ドメイン`を利用します。証明書の運用が分かりやすくなります。
- Windows単体で始める場合: 現在の`http://192.168.1.100:8000`は維持し、QRは手入力・選択式を使用します。カメラ利用を始める段階で上記HTTPS構成へ切り替えます。

## 確認

1. `https://192.168.1.100/mobile/scan`をiPhone Safariで開きます。
2. Safariのカメラ権限を許可します。
3. 「背面カメラで読み取る」を押します。
4. 製品QRまたは機械QRを読み取り、入力欄に値が入ることを確認します。

HTTPSでない場合は、画面に理由を表示し、カメラボタンを無効にします。これはiOSの制約であり、FastAPI側だけで解除はできません。
