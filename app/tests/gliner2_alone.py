"""Makes a tiny GLiNER 2 model in a folder and loads it in a process without a network (test_names_real.py)."""
import os
import socket
import sys
from pathlib import Path

os.environ["HF_HOME"] = str(Path(sys.argv[1]).parent / "empty")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gliner2 import AutoExtractor  # noqa: E402
from gliner2.configuration import ExtractorConfig  # noqa: E402
from tokenizers import Tokenizer, models, pre_tokenizers, trainers  # noqa: E402
from transformers import DebertaV2Config, PreTrainedTokenizerFast  # noqa: E402

from tealeaves.privacy import names  # noqa: E402

asked = []


def refuse(*a, **_k):
    asked.append(a)
    raise OSError("no network here")


socket.getaddrinfo = socket.socket.connect = refuse
words = Tokenizer(models.Unigram())
words.pre_tokenizer = pre_tokenizers.Metaspace()
words.train_from_iterator(["met ana in the park person entities 小明"] * 50, trainers.UnigramTrainer(
    vocab_size=60, special_tokens=["[PAD]", "[CLS]", "[SEP]", "[UNK]", "[MASK]"], unk_token="[UNK]"))
tokenizer = PreTrainedTokenizerFast(tokenizer_object=words, pad_token="[PAD]", cls_token="[CLS]", sep_token="[SEP]", unk_token="[UNK]",
                                    mask_token="[MASK]")
encoder = DebertaV2Config(vocab_size=len(tokenizer), hidden_size=32, num_hidden_layers=1, num_attention_heads=2, intermediate_size=32,
                          relative_attention=True, position_buckets=32, position_biased_input=False, norm_rel_ebd="layer_norm",
                          share_att_key=True, pos_att_type="p2c|c2p")
AutoExtractor.from_config(ExtractorConfig(model_name="microsoft/mdeberta-v3-base"), encoder_config=encoder,
                          tokenizer=tokenizer).save_pretrained(sys.argv[1])
names.gliner_2_folder = lambda: sys.argv[1]
folder = Path(sys.argv[1])
names.GLINER_2_FILES = {f.relative_to(folder).as_posix(): names._sha256(f) for f in folder.rglob("*") if f.is_file()}
detector = names.Gliner2Detector((0.01, 0.01))
found = detector.find(["met ana in the park", "和小明去", ""])
assert len(found) == 3 and found[0] and not asked, (found, asked)
