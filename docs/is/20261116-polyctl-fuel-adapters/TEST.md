# TEST: 20261116-polyctl-fuel-adapters

Sınanan: dal `is/20261116-polyctl-fuel-adapters`, çalışma ağacı (geliştiricinin hazırladığı değişiklikler dizinde, commit edilmemiş). Python: `~/Projects/polyctl/.venv/bin/python`, `PYTHONPATH=<worktree>/src`. Canlı URL kanıt sayılmadı.

| Kontrol | Sonuç | Kanıt |
|---|---|---|
| K1 qoder: yalnız `qoder`, sonra yalnız `qodercli` ikilisi PATH'te | geçti | `pytest tests/test_qoder_cli.py -k binary`: 1 geçti |
| K2 grok.json bayrakları fixture'da; `--always-approve` trust_all | geçti | `pytest tests/test_grok_cli.py`: 3 geçti |
| K3 command-code trust_none null, reviewer uygun değil | geçti | `pytest tests/test_command_code_cli.py -k reviewer`: 1 geçti; `reviewer_eligibility` False |
| K4 readme/adapter_set/adapter_layers, README iki dil, vendors.json | geçti | kapı komutu: 27 geçti; `vendors.json` grok `traycer: true` |
| K5 diff içinde yol/e-posta/anahtar yok | geçti | `git diff origin/main` eklenen satırlarda desen taraması: tek eşleşme ANALIZ.md içindeki kontrolün kendi desen metni, gerçek sır yok |
| K6 qoder.json'da "billed 0" yok; bayraklar documented; Eylül ölçümleri sürüm etiketli | geçti | `grep -c "billed 0"` = 0; `flags_verified` documented; `verified_version` qodercli 1.1.59; test `..._no_billed_zero_claim` geçti |
| K7 pre-push tam paketi | geçti | `pytest -q -x -n 4 --dist loadfile`: 5944 geçti, 34 atlandı (11 dk 15 sn) |
| Regresyon: adaptör sayımı/katmanlar | geçti | test_adapter_set, test_adapter_layers kapıda geçti |
| Regresyon: README tablo senkronu (iki dil) | geçti | test_readme_adapters geçti |
| Regresyon: reviewer uygunluğu, trust_all yalnız implementer | geçti | grok False, command-code False, qoder True (trust_none ile); trust_all hiçbirinde reviewer argv'sine girmiyor |

Not: sistemdeki `python3` pytest içermiyor; `rtk` yeniden yazımı `pytest` ikilisini bulamadı. Koşular proje venv'i ile yapıldı. Gerçek qodercli/grok/cmd ikilileri kurulu olmadığından bayraklar yalnız belgeye/fixture'a karşı sınandı, çalıştırılmadı (adaptörler de "documented" diyor).

## Kalanlar

Yok.
