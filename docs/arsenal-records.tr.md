# Arsenal Ortak Kayıt Sözleşmesi (`arsenal-kayit/1`)

[English](arsenal-records.md) | **Türkçe**

Bu belge Arsenal araçlarının paylaştığı ortak sözlüğü, JSONL kayıt biçimini (`arsenal-kayit/1`), kayıt yerini, tek çağırma biçimini ve `polyctl records` doğrulama/okuma komutlarını tanımlar.

Diğer araçlar `polyctl` kodunu içeri almaz; bu belgeye ve `src/polyctl/schemas/arsenal-kayit-1.schema.json` şemasına uyarak kendi satırlarını yazar. `polyctl` bu sözleşmede gözlem ve doğrulama katmanı olarak durur.

## Ortak sözlük

| Terim | Tanım |
| --- | --- |
| `item` | İş kuyruğundaki tek bir iş kalemi kimliği (ör. bir iş kartı ya da görev numarası). |
| `lane` | Paralel yürütme kulvarı; işin hangi çalışma akışında veya iş ağacında ilerlediğini belirtir. |
| `run` | Tek bir çalıştırma veya otomasyon koşusu kimliği. |
| `slice` | Planlanmış bir işin bölünmüş, doğrulanabilir teslimat dilimi. |
| `gate` | İlerleme ya da commit öncesi zorunlu doğrulama kapısı (ör. test, derleme, inceleme). |
| `ledger` | Yalnız eklemeli, bütünlüğü korunan yerel olay ya da denetim defteri. |
| `quota` | Kullanım limiti, hız sınırı veya sağlayıcı kota havuzu adı. |
| `source` | İşin ya da ölçümün geldiği kaynak sistem, depo veya sağlayıcı. |
| `card` | Bir iş kaleminin kabul ölçütlerini, durumunu ve geri alma adımını taşıyan iş kartı. |

## Kayıt biçimi (`arsenal-kayit/1`)

Her satır tek bir JSON nesnesidir (JSONL). Bilinmeyen veya uygulanamayan isteğe bağlı alanlar `null` olarak yazılır; alanlar atlanmaz. Sır (API anahtarı, token, parola), mesaj içeriği ve kişisel dosya yolları (`$HOME` vb.) hiçbir alana yazılmaz.

| Alan | Tür | Zorunlu | Açıklama |
| --- | --- | --- | --- |
| `v` | `string` | Evet | Sürüm etiketi; sabit `"arsenal-kayit/1"`. |
| `ts` | `string` | Evet | UTC ISO 8601 zaman damgası, `Z` ile biter (`YYYY-MM-DDTHH:MM:SSZ`). |
| `tool` | `string` | Evet | Kaydı yazan aracın kısa adı (`[a-z0-9][a-z0-9._-]{0,63}`). |
| `kind` | `string` | Evet | Olay türü: `verify`, `review`, `commit-ok`, `commit`, `gate`, `run`, `quota`, `usage`, `measure`, `doctor`, `backup`, `release`, `alert`. |
| `ok` | `boolean \| null` | Evet | Başarılıysa `true`, başarısızsa `false`, sonuçsuz/bilgi amaçlıysa `null`. |
| `item` | `string \| null` | Hayır | İş kalemi kimliği (`item`). |
| `lane` | `string \| null` | Hayır | Çalışma kulvarı (`lane`). |
| `run` | `string \| null` | Hayır | Koşu kimliği (`run`). |
| `slice` | `string \| null` | Hayır | Dilim kimliği (`slice`). |
| `gate` | `string \| null` | Hayır | Kapı veya profil adı (`gate`). |
| `source` | `string \| null` | Hayır | Kaynak sistem adı (`source`). |
| `quota` | `string \| null` | Hayır | Kota havuzu ya da limit adı (`quota`). |
| `cost_usd` | `number \| null` | Hayır | ABD doları cinsinden maliyet (`>= 0`). |
| `detail` | `string \| null` | Hayır | Kısa özet, en çok 500 karakter; sır, mesaj gövdesi ve kişisel yol içermez. |
| `undo` | `string \| null` | Hayır | Geri alma komutu veya işareti, en çok 500 karakter. |

Örnek kayıt satırı aşağıdadır.

```json
{"v":"arsenal-kayit/1","ts":"2026-12-05T12:00:00Z","tool":"polyctl","kind":"verify","ok":true,"item":null,"lane":null,"run":null,"slice":"S1","gate":"quick","source":null,"quota":null,"cost_usd":null,"detail":"verify profile=quick exit=0","undo":null}
```

Şema dosyası `src/polyctl/schemas/arsenal-kayit-1.schema.json` yolunda paketlenir.

## Kayıt yeri ve isteğe bağlı yazım

Tüm araçlar kayıtlarını şu yol kalıbına yazar:

```text
${ARSENAL_RECORDS_DIR:-${XDG_STATE_HOME:-~/.local/state}/arsenal/records}/<tool>/<YYYY-MM-DD>.jsonl
```

- `ARSENAL_RECORDS_DIR` tanımlı ve boş değilse kök dizin olarak kullanılır.
- Aksi halde `XDG_STATE_HOME` varsa `$XDG_STATE_HOME/arsenal/records`, yoksa `~/.local/state/arsenal/records` kullanılır.
- Tarih (`<YYYY-MM-DD>`) kaydın `ts` alanındaki UTC günüdür.

`polyctl` kendi `verify`, `review`, `commit-ok` ve `commit` sonuçlarını `tool:"polyctl"` ile **yalnızca kayıt kökü dizini zaten varsa** yazar. Kök dizin yoksa hiçbir dosya veya dizin oluşturulmaz ve davranış değişmez. Geri almak için kayıt kökü dizinini kaldırmak yeterlidir.

İsteğe bağlı ortam değişkenleri `polyctl` tarafından yazılan kayıtların bağlam alanlarını doldurur (tanımsız veya boş değerler `null` yazılır; değerler uzunluk kırpmasından önce gizli desen maskesinden ve `$HOME` -> `~` çevirisinden geçer):

- `ARSENAL_ITEM` — `item` alanını doldurur.
- `ARSENAL_LANE` — `lane` alanını doldurur.
- `ARSENAL_RUN` — `run` alanını doldurur.
- `ARSENAL_SOURCE` — `source` alanını doldurur.

Makine olay günlüğü `~/.polyctl/events.jsonl` ve proje defterleri (`.polyctl/ledger/`) bu sözleşmeden etkilenmez; biçimleri, zincirleri ve kanca çıkış kodları aynı kalır.

## Tek çağırma biçimi

> **Not:** Bu üç alt komut Arsenal ekosistemi sözleşmesidir. `polyctl`'de bugün yalnız `polyctl mcp` vardır; `where --json` ve `doctor --json` henüz uygulanmadı.

Arsenal ekosistemindeki her araç otomasyon ve sağlık denetimi için aynı üç alt komutu sunar:

- `<araç> doctor --json` — aracın kurulumunu, yapılandırmasını ve bağımlılıklarını JSON olarak raporlar.
- `<araç> where --json` — aracın kullandığı durum, defter ve kayıt yollarını JSON olarak bildirir.
- `<araç> mcp` — aracın MCP sunucusunu standart girdi/çıktı üzerinden başlatır.

Ortak çıkış kodları:

- `0`: temiz / başarılı.
- `2`: kullanım hatası, geçersiz argüman veya okunamayan girdi/kaynak.
- `3`: bulgu var / kapı reddi / doğrulama başarısız.

## `polyctl records` komutları

Doğrulama (`PATH` bir dosya ya da dizin olabilir; bozuk satırlar için dosya adı, satır numarası ve alan adı yazılır, satırın değeri asla yazılmaz):

```bash
polyctl records validate ~/.local/state/arsenal/records
polyctl records validate path/to/records.jsonl --json
```

`polyctl records validate` çıkış kodları:

- `0`: tüm satırlar şemaya uygun (temiz).
- `3`: en az bir bozuk satır veya şema bulgusu var.
- `2`: yol bulunamadı, okunamadı veya geçersiz kullanım.

Son kayıtları okuma ve süzme:

```bash
polyctl records tail --tool polyctl --since 2h -n 20
polyctl records tail --tool polyctl --since today --json
polyctl records tail --since 2026-12-05 -n 0 --json
```
