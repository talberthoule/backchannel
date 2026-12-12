"""Pinned Hugging Face revisions and expected file sizes and SHA-256 digests."""

ARTIFACTS = {
    "local-fluid-speech-pro": {
        "repo": "FluidVoice-Labs/fluid-speech-pro-onnx",
        "revision": "fa588e9f87f1b9ad0ca2e2d8f7eaf84dc3803581",
        "files": {
            "config.json": [
                98,
                "21565538716b1cb134a096e3df9fa3f27f0470bc09c596d9faa578dc27d945d5"
            ],
            "decoder_joint-model.onnx": [
                7806,
                "8ff04dafa841e65a1ba96fc8e34e782afb5ee317ac5152c9ea4105abae2c0061"
            ],
            "decoder_joint-model.onnx.data": [
                72548352,
                "2e264a39591e1e60ac493bc060659567ebe487f9f24b5fa1955edf86836f41fd"
            ],
            "encoder-model.onnx": [
                895723,
                "60631ef8cb1df07efe6e1998b56ac0fb2fda870585fefcf4948ace6bbf361b89"
            ],
            "encoder-model.onnx.data": [
                2594971648,
                "c350bf36065c3b076429d1dd458c86952d5aed49d8cfba6da803944bc60cf58e"
            ],
            "vocab.txt": [
                93939,
                "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"
            ]
        }
    },
    "local-nemotron-unified-asr": {
        "repo": "pisar/nemotron-unified-asr-0.6b-sherpa-onnx",
        "revision": "7691099b36bdb2978117a78834442435e55d59f3",
        "files": {
            "decoder.onnx": [
                9223194,
                "18753da5ca260c9252106d9bb9574ff7d14273d7b064daf74ab90fd6db785b32"
            ],
            "encoder.onnx": [
                659249623,
                "cc129abcd7f8374bf421d29282047c746c154ca98b6435b358d0cafc926c7250"
            ],
            "joiner.onnx": [
                3713589,
                "4ca733f529e8c695ff971f9a6b940b7909cc9766dffb1e2c854fed759e87edbf"
            ],
            "tokens.txt": [
                42928,
                "94139a0b2134fd40664ca72260026fa8a073336bb2f062239c8ecde2c8031763"
            ]
        }
    },
    "nemotron-3-diarization": {
        "repo": "nvidia/Nemotron-3-Diarization",
        "revision": "52a432672732425e4c19765b9fec9b5810e6f4ba",
        "files": {
            "Nemotron-3-Diarization.q8_0.gguf": [
                107012128,
                "08456d9e22cd9a323c0364d98375f3746d6e68507ebb705cd46438c534c7a3a1"
            ]
        }
    }
}
