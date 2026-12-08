Foto di test per il rilevatore di uccelli (`tests/test_birds.py`).
Ogni immagine `*.jpg` / `*.png` in questa cartella deve contenere **almeno un uccello ben visibile**: il test controlla che venga riconosciuto.
Serve anche il modello (`~/.cameradeck/models/yolox_nano.onnx`, o la variabile `CAMERADECK_TEST_MODEL`) e `onnxruntime`; senza, il test viene saltato.
Con `CAMERADECK_TEST_IMAGES=/percorso/cartella` si usa un'altra cartella di immagini.
