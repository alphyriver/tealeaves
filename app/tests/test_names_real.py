"""The name model's training and loading with real PyTorch and transformers (#67), on a tiny model built here from
nothing, so no download is needed. Skipped where PyTorch isn't installed (CI's test job); test_names.py covers the
same code with stand-ins. All names are invented.
"""
import random
import subprocess
import sys
from pathlib import Path

import pytest

torch = pytest.importorskip("torch")
transformers = pytest.importorskip("transformers")

from tealeaves.privacy import names, names_train  # noqa: E402

_SYL = ["zor", "blax", "quin", "tes", "mir", "el", "da", "tov", "iq", "bran", "noch", "ys", "ol", "de", "kad", "rim",
        "pel", "lin", "ore", "vex", "tha", "lio", "qua", "drun"]
_rng = random.Random(3)
NAMES = sorted({"".join(_rng.sample(_SYL, 2)) for _ in range(200)})[:60]  # invented
FRAMES = ["see you later {} ok", "{} is coming over tonight", "did {} reply yet", "ask {} lah",
          "eh {} where are you", "{} said the food was good"]
FILLER = ["the bus is late again", "ok see you at seven", "dinner at home tonight", "where are you now",
          "food was good lah", "reply when you can"]


@pytest.fixture(scope="module")
def tiny_base(tmp_path_factory):
    """A one-layer BERT with a word-piece vocabulary learned from the sentences below."""
    from tokenizers import Tokenizer, models, pre_tokenizers, processors, trainers
    from transformers import BertConfig, BertModel, PreTrainedTokenizerFast

    corpus = [f.format(n) for f in FRAMES for n in NAMES] + FILLER
    tok = Tokenizer(models.WordPiece(unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.BertPreTokenizer()
    tok.train_from_iterator(corpus, trainers.WordPieceTrainer(
        vocab_size=200, special_tokens=["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]"]))
    tok.post_processor = processors.TemplateProcessing(
        single="[CLS] $A [SEP]", special_tokens=[("[CLS]", tok.token_to_id("[CLS]")),
                                                 ("[SEP]", tok.token_to_id("[SEP]"))])
    fast = PreTrainedTokenizerFast(tokenizer_object=tok, unk_token="[UNK]", pad_token="[PAD]", cls_token="[CLS]",
                                   sep_token="[SEP]", mask_token="[MASK]")
    d = tmp_path_factory.mktemp("tiny-base")
    fast.save_pretrained(d)
    torch.manual_seed(0)
    BertModel(BertConfig(vocab_size=fast.vocab_size, hidden_size=32, num_hidden_layers=1, num_attention_heads=2,
                         intermediate_size=64, max_position_embeddings=512)).save_pretrained(d)
    return str(d)


def _examples(pool, k, seed):
    rng = random.Random(seed)
    out = []
    for _ in range(k):
        name, frame = rng.choice(pool), rng.choice(FRAMES)
        text = frame.format(name)
        s = text.index(name)
        out.append(names_train.Example(text, [(s, s + len(name), False)]))
    return out + [names_train.Example(f) for f in FILLER]


def test_a_tiny_model_trains_saves_loads_and_finds_names(tiny_base, tmp_path):
    st = names_train.Settings(base=tiny_base, device="cpu", epochs=12, batch_size=8, learning_rate=5e-3,
                              max_length=32)
    model, tokenizer = names_train.train(_examples(NAMES, 300, 1), st)
    out = tmp_path / "v1"
    model.save_pretrained(out)
    tokenizer.save_pretrained(out)
    det = names.TrainedDetector(str(out), threshold=0.5, device="cpu", max_length=16, stride=4, batch_size=2)
    assert det.outside == 0 and det.name == "v1"
    held = [names_train.Example(e.text, [(s, t, True) for s, t, _h in e.spans]) for e in _examples(NAMES, 12, 2)]
    result = names_train.evaluate(det, held)
    # the same model read from memory, as a run in groups does (#316), finds what it finds from its folder
    texts = [e.text for e in held]
    from_disk = names.TrainedDetector(str(out)).find(texts)
    in_memory = names.TrainedDetector.in_memory(model, tokenizer).find(texts)
    assert [[(s, e) for s, e, _p in row] for row in in_memory] == [[(s, e) for s, e, _p in row] for row in from_disk]
    assert result["mentions"] == 12 and result["mentions_lower"] == 12
    assert result["caught"] >= 10  # a tiny model learns little; this checks the labels, saving and reading back
    assert result["words_without_names"] > 0
    # a text longer than one window (16 tokens here) is read in overlapping pieces, and every span comes back as
    # whole words of the text
    long = " ".join(["ok see you at seven"] * 6 + [f"ask {NAMES[0]} lah"])
    assert len(det.tokenizer(long)["input_ids"]) > 16
    (spans,) = det.find([long])
    words = set(long.split())
    assert all(0 <= s < e <= len(long) and set(long[s:e].split()) <= words for s, e, _p in spans)
    (alone,) = det.find([f"ask {NAMES[0]} lah"])
    assert [(s, e) for s, e, _p in alone] == [(4, 4 + len(NAMES[0]))]


def test_gliner_2_loads_from_its_folder_alone(tmp_path):
    """A model of a few words, whose settings name the model that it was made from, as the
    real one's do. Nothing asks for that one, nor for a network."""
    pytest.importorskip("gliner2")
    script = Path(__file__).with_name("gliner2_alone.py")
    done = subprocess.run([sys.executable, str(script), str(tmp_path / "model")], capture_output=True, text=True,
                          cwd=Path(__file__).resolve().parents[1])
    assert done.returncode == 0, done.stderr[-2000:]
