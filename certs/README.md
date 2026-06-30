# HTTPS証明書

この標準モデルには、特定PC・特定IP向けの証明書は同梱していません。
導入先のサーバーIPまたはローカルDNS名に合わせて、証明書を新規作成してください。

例: `mes.local` で運用する場合は、`mes.local.pem` と `mes.local-key.pem` を作成し、Caddyfile側のパスも合わせてください。
