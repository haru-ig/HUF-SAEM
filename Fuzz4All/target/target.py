import glob
import os
import random
import time
from enum import Enum
from typing import Any, Dict, List, Tuple, Union

import torch
from rich.progress import track

from Fuzz4All.model import make_model
from Fuzz4All.util.api_request import create_config, request_engine
from Fuzz4All.util.Logger import LEVEL, Logger
from Fuzz4All.util.util import simple_parse

try:
    import ollama

    HAS_OLLAMA = True
except ImportError:
    HAS_OLLAMA = False


def is_ollama_model(model_name: str) -> bool:
    return model_name.startswith("ollama/")


def get_ollama_model_name(model_name: str) -> str:
    if is_ollama_model(model_name):
        return model_name.split("/", 1)[1]
    return model_name


class FResult(Enum):
    SAFE = 1  # validation returns okay
    FAILURE = 2  # validation contains error (something wrong with validation)
    ERROR = 3  # validation returns a potential error (look into)
    LLM_WEAKNESS = (
        4  # the generated input is ill-formed due to the weakness of the language model
    )
    TIMED_OUT = 10  # timed out, can be okay in certain targets


# base class file for target, used for user defined system targets
# the point is to separately define oracles/fuzzing specific functions/and usages
# target should be a stateful objects which has some notion of history (keeping a state of latest prompts)
class Target(object):
    def __init__(self, language="c", timeout=10, folder="/", **kwargs):
        self.language = language
        self.folder = folder
        self.timeout = timeout
        self.CURRENT_TIME = time.time()
        # model based variables
        self.batch_size = kwargs["bs"]
        self.temperature = kwargs["temperature"]
        self.max_length = kwargs["max_length"]
        self.device = kwargs["device"]
        self.model_name = kwargs["model_name"]
        self.model = None
        self.backend = "huggingface"
        # loggers
        self.g_logger = Logger(self.folder, "log_generation.txt", level=kwargs["level"])
        self.v_logger = Logger(self.folder, "log_validation.txt", level=kwargs["level"])
        # main logger for system messages
        self.m_logger = Logger(self.folder, "log.txt")
        # system messages for prompting
        self.SYSTEM_MESSAGE = None
        self.AP_SYSTEM_MESSAGE = "You are an auto-prompting tool"
        self.AP_INSTRUCTION = (
            "Please summarize the above documentation in a concise manner to describe the usage and "
            "functionality of the target "
        )
        # prompt based variables
        self.hw = kwargs["use_hw"]
        self.no_input_prompt = kwargs["no_input_prompt"]
        # Fuzz4All-style autoprompting (opt-in). When enabled, auto_prompt() runs
        # the original GPT-based prompt search regardless of no_input_prompt.
        self.autoprompting = kwargs.get("autoprompting", False)
        self.autoprompt_model = kwargs.get("autoprompt_model", "gpt-4")
        self.prompt_used = None
        self.prompt = None
        self.initial_prompt = None
        self.prev_example = None
        # prompt strategies
        self.se_prompt = self.wrap_in_comment(
            "Please create a semantically equivalent program to the previous "
            "generation"
        )
        self.m_prompt = self.wrap_in_comment(
            "Please create a mutated program that modifies the previous generation"
        )
        self.c_prompt = self.wrap_in_comment(
            "Please combine the two previous programs into a single program"
        )
        self.p_strategy = kwargs["prompt_strategy"]
        # eos based
        self.special_eos = None
        if "model_name" in kwargs:
            self.model_name = kwargs["model_name"]
        if "target_name" in kwargs:
            self.target_name = kwargs["target_name"]

    @staticmethod
    def _create_prompt_from_config(config_dict: Dict[str, Any]) -> Dict:
        """Read the prompt ingredients via a config file."""
        documentation, example_code, hand_written_prompt = None, None, None

        # read the prompt ingredients from the config file
        target = config_dict["target"]
        path_documentation = target["path_documentation"]
        if path_documentation is not None:
            documentation = open(path_documentation, "r").read()
        path_example_code = target["path_example_code"]
        if path_example_code is not None:
            example_code = open(path_example_code, "r").read()
        trigger_to_generate_input = target["trigger_to_generate_input"]
        input_hint = target["input_hint"]
        path_hand_written_prompt = target["path_hand_written_prompt"]
        if path_hand_written_prompt is not None:
            hand_written_prompt = open(path_hand_written_prompt, "r").read()
        target_string = target["target_string"]
        dict_compat = {
            "docstring": documentation,
            "example_code": example_code,
            "separator": trigger_to_generate_input,
            "begin": input_hint,
            "hw_prompt": hand_written_prompt,
            "target_api": target_string,
        }
        return dict_compat

    def write_back_file(self, code: str):
        raise NotImplementedError

    def _backend_generate(
        self, prompt: str, n: int = 1, temperature=None, seed=None
    ) -> List[str]:
        """Generate n samples from `prompt` using the active backend.

        Routes to Ollama or HuggingFace depending on self.backend so that both
        the main generation loop and prompt scoring work regardless of backend.
        The Ollama chat API returns one completion per call, so we loop n times.
        """
        if getattr(self, "backend", None) == "ollama" and HAS_OLLAMA:
            options = {} if temperature is None else {"temperature": temperature}
            outs = []
            for i in range(n):
                # seed (optional): a distinct sampling seed per sample, so n
                # requests with the same prompt cannot come back identical.
                opts = dict(options, seed=seed + i) if seed is not None else options
                response = ollama.chat(
                    model=self.ollama_model_name,
                    messages=[{"role": "user", "content": prompt}],
                    options=opts or None,
                )
                content = response["message"]["content"]
                code = simple_parse(content)
                outs.append(code if code else content)
            return outs
        return self.model.generate(
            prompt,
            batch_size=n,
            temperature=self.temperature if temperature is None else temperature,
            max_length=self.max_length,
        )

    # each target defines their way of validating prompts (can overwrite)
    def validate_prompt(self, prompt: str):
        # Score a candidate prompt by sampling a batch and counting the unique,
        # compilable programs it yields (identical scoring to upstream Fuzz4All).
        fos = self._backend_generate(
            prompt, n=self.batch_size, temperature=self.temperature
        )
        unique_set = set()
        score = 0
        # Prompt scoring only asks "does this compile?"; running the full
        # differential oracle here would multiply the cost of the prompt search
        # for no extra signal.
        self._scoring_prompt = True
        for fo in fos:
            code = self.prompt_used["begin"] + "\n" + fo
            wb_file = self.write_back_file(code)
            result, _ = self.validate_individual(wb_file)
            if (
                result == FResult.SAFE
                and self.filter(code)
                and self.clean_code(code) not in unique_set
            ):
                unique_set.add(self.clean_code(code))
                score += 1
        self._scoring_prompt = False
        return score

    # each target defines their way of validating prompts
    # for example we might want to encode the prompt as a docstring comment to facilitate better generation using
    # smaller LLMs
    def wrap_prompt(self, prompt: str) -> str:
        raise NotImplementedError

    def wrap_in_comment(self, prompt: str) -> str:
        raise NotImplementedError

    def _create_auto_prompt_message(self, message: str) -> List[dict]:
        return [
            {"role": "system", "content": self.AP_SYSTEM_MESSAGE},
            {"role": "user", "content": message + "\n" + self.AP_INSTRUCTION},
        ]

    def auto_prompt(self, **kwargs) -> str:
        os.makedirs(self.folder + "/prompts", exist_ok=True)

        # if we have already done auto-prompting, just return the best prompt
        if os.path.exists(self.folder + "/prompts/best_prompt.txt"):
            self.m_logger.logo("Use existing prompt ... ", level=LEVEL.INFO)
            with open(
                self.folder + "/prompts/best_prompt.txt", "r", encoding="utf-8"
            ) as f:
                return f.read()
        if self.autoprompting:
            # Upstream Fuzz4All autoprompting: use an API LLM to author candidate
            # prompts, score each by generating with the *target* model, keep best.
            # Takes precedence over no_input_prompt when explicitly enabled.
            self.m_logger.logo(
                f"Auto-prompting with {self.autoprompt_model} ... ", level=LEVEL.INFO
            )
            message = kwargs["message"]
            # first run with temperature 0.0 to get the greedy prompt
            config = create_config(
                {},
                self._create_auto_prompt_message(message),
                max_tokens=500,
                temperature=0.0,
                model=self.autoprompt_model,
            )
            response = request_engine(config)
            greedy_prompt = self.wrap_prompt(response.choices[0].message.content)
            with open(
                self.folder + "/prompts/greedy_prompt.txt", "w", encoding="utf-8"
            ) as f:
                f.write(greedy_prompt)
            # repeated runs with temperature 1 to get additional prompts;
            # choose the prompt with the max score
            best_prompt, best_score = greedy_prompt, self.validate_prompt(greedy_prompt)
            with open(self.folder + "/prompts/scores.txt", "a") as f:
                f.write(f"greedy score: {str(best_score)}")
            for i in track(range(3), description="Generating prompts..."):
                config = create_config(
                    {},
                    self._create_auto_prompt_message(message),
                    max_tokens=500,
                    temperature=1,
                    model=self.autoprompt_model,
                )
                response = request_engine(config)
                prompt = self.wrap_prompt(response.choices[0].message.content)
                with open(
                    self.folder + "/prompts/prompt_{}.txt".format(i),
                    "w",
                    encoding="utf-8",
                ) as f:
                    f.write(prompt)
                score = self.validate_prompt(prompt)
                if score > best_score:
                    best_score = score
                    best_prompt = prompt
                with open(self.folder + "/prompts/scores.txt", "a") as f:
                    f.write(f"\n{i} prompt score: {str(score)}")
        elif kwargs["no_input_prompt"]:
            self.m_logger.logo("Without any input prompt ... ", level=LEVEL.INFO)
            best_prompt = (
                f"{self.prompt_used['separator']}\n{self.prompt_used['begin']}"
            )
        elif kwargs["hw"]:
            self.m_logger.logo("Use handwritten prompt ... ", level=LEVEL.INFO)
            best_prompt = self.wrap_prompt(kwargs["hw_prompt"])
        else:
            raise NotImplementedError(
                "No prompt strategy selected: enable fuzzing.autoprompting, set "
                "no_input_prompt: true, or provide a hand-written prompt."
            )

        # dump best prompt
        with open(self.folder + "/prompts/best_prompt.txt", "w", encoding="utf-8") as f:
            f.write(best_prompt)

        return best_prompt

    def initialize(self):
        self.m_logger.logo(
            "Initializing ... this may take a while ...", level=LEVEL.INFO
        )
        self.m_logger.logo("Loading model ...", level=LEVEL.INFO)
        eos = [
            self.prompt_used["separator"],
            "<eom>",  # for codegen2
            self.se_prompt,
            self.m_prompt,
            self.c_prompt,
        ]
        if hasattr(self, "config_dict"):
            llm = self.config_dict["llm"]
            model_name = llm["model_name"]
            additional_eos = llm.get("additional_eos", [])
            if additional_eos:
                eos = eos + additional_eos
        else:
            model_name = self.model_name

        if self.special_eos is not None:
            eos = eos + [self.special_eos]

        if HAS_OLLAMA and is_ollama_model(model_name):
            self.backend = "ollama"
            self.ollama_model_name = get_ollama_model_name(model_name)
            self.model = None
            self.m_logger.logo(
                f"Ollama model selected: {self.ollama_model_name}", level=LEVEL.INFO
            )
        else:
            self.backend = "huggingface"
            self.model = make_model(
                eos=eos,
                model_name=model_name,
                device=self.device,
                max_length=self.max_length,
            )
            self.m_logger.logo("HuggingFace model loaded", level=LEVEL.INFO)

        self.initial_prompt = self.auto_prompt(
            message=self.prompt_used["docstring"],
            hw_prompt=self.prompt_used["hw_prompt"] if self.hw else None,
            hw=self.hw,
            no_input_prompt=self.no_input_prompt,
        )
        self.prompt = self.initial_prompt
        # Phase 1 hook: inject source-aware constraints if coordinator is attached
        if getattr(self, "_huf_saem_coordinator", None) is not None:
            aug = self._huf_saem_coordinator.get_source_aware_prompt_augmentation()
            if aug:
                self.apply_source_aware_prompt(aug)
        self.m_logger.logo("Done", level=LEVEL.INFO)

    def _diverse(self):
        """DiverseGenerator when fuzzing.diverse_generation.enabled, else None."""
        if not hasattr(self, "_dg"):
            self._dg = None
            cfg = getattr(self, "config_dict", {}).get("fuzzing", {}).get("diverse_generation") or {}
            if cfg.get("enabled"):
                from Fuzz4All.huf_saem.diverse_generation import DiverseGenerator

                self._dg = DiverseGenerator(
                    cfg, self.prompt_used["separator"], self.prompt_used["begin"], self.wrap_in_comment
                )
                self.m_logger.logo(f"Diverse generation enabled (dedup preloaded: {self._dg.preloaded})", level=LEVEL.INFO)
        return self._dg

    def _diverse_generate(self, dg) -> List[str]:
        import json

        def call_llm(prompt, options):
            self.g_logger.logo(prompt, level=LEVEL.VERBOSE)
            if getattr(self, "backend", None) == "ollama" and HAS_OLLAMA:
                response = ollama.chat(
                    model=self.ollama_model_name,
                    messages=[{"role": "user", "content": prompt}],
                    options=options or None,
                )
                content = response["message"]["content"]
                code = simple_parse(content)
                return code if code else content
            return self.model.generate(
                prompt, batch_size=1, temperature=options.get("temperature", self.temperature),
                max_length=self.max_length,
            )[0]

        code, info = dg.generate(call_llm)
        with open(os.path.join(self.folder, "diverse_log.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({k: v for k, v in info.items() if k != "prompt"}) + "\n")
        return [code]

    def generate_model(self) -> List[str]:
        dg = self._diverse()
        if dg is not None:
            return self._diverse_generate(dg)
        self.g_logger.logo(self.prompt, level=LEVEL.VERBOSE)
        if getattr(self, "backend", None) == "ollama" and HAS_OLLAMA:
            response = ollama.chat(
                model=self.ollama_model_name,
                messages=[{"role": "user", "content": self.prompt}],
            )
            content = response["message"]["content"]
            code = simple_parse(content)
            return [code if code else content]
        else:
            return self.model.generate(
                self.prompt,
                batch_size=self.batch_size,
                temperature=self.temperature,
                max_length=1024,
            )

    def generate(self, **kwargs) -> Union[List[str], bool]:
        try:
            fos = self.generate_model()
        except RuntimeError:
            # catch cuda out of memory error.
            self.m_logger.logo("cuda out of memory...", level=LEVEL.INFO)
            del self.model
            torch.cuda.empty_cache()
            return False
        new_fos = []
        for fo in fos:
            self.g_logger.logo("========== sample =========", level=LEVEL.VERBOSE)
            new_fos.append(self.clean(self.prompt_used["begin"] + "\n" + fo))
            self.g_logger.logo(
                self.clean(self.prompt_used["begin"] + "\n" + fo), level=LEVEL.VERBOSE
            )
            self.g_logger.logo("========== sample =========", level=LEVEL.VERBOSE)
        return new_fos

    # helper for updating
    def filter(self, code: str) -> bool:
        raise NotImplementedError

    # difference between clean and clean_code (honestly just backwards compatibility)
    # but the point is that clean should be applied as soon as generation whereas clean code is used
    # more so for filtering
    def clean(self, code: str) -> str:
        raise NotImplementedError

    def clean_code(self, code: str) -> str:
        raise NotImplementedError

    def update_strategy(self, new_code: str) -> str:
        while 1:
            strategy = random.randint(0, self.p_strategy)
            # generate new code using separator
            if strategy == 0:
                return f"\n{new_code}\n{self.prompt_used['separator']}\n"
            # mutate existing code
            elif strategy == 1:
                return f"\n{new_code}\n{self.m_prompt}\n"
            # semantically equivalent code generation
            elif strategy == 2:
                return f"\n{new_code}\n{self.se_prompt}\n"
            # combine previous two code generations
            else:
                if self.prev_example is not None:
                    return f"\n{self.prev_example}\n{self.prompt_used['separator']}\n{self.prompt_used['begin']}\n{new_code}\n{self.c_prompt}\n"

    # update
    def update(self, **kwargs):
        dg = self._diverse()
        if dg is not None:
            for result, code in kwargs["prev"]:
                if result == FResult.SAFE and self.filter(code):
                    dg.accept(self.clean_code(code))
            return
        new_code = ""
        for result, code in kwargs["prev"]:
            if (
                result == FResult.SAFE
                and self.filter(code)
                and self.clean_code(code) != self.prev_example
            ):
                new_code = self.clean_code(code)
        if new_code != "" and self.p_strategy != -1:
            self.prompt = (
                self.initial_prompt
                + self.update_strategy(new_code)
                + self.prompt_used["begin"]
                + "\n"
            )
            self.prev_example = new_code

    # validation
    def validate_individual(self, filename) -> (FResult, str):
        raise NotImplementedError

    def parse_validation_message(self, f_result, message, file_name):
        # TODO: rewrite to include only status in TRACE but full message in VERBOSE
        self.v_logger.logo("Validating {} ...".format(file_name), LEVEL.TRACE)
        if f_result == FResult.SAFE:
            self.v_logger.logo("{} is safe".format(file_name), LEVEL.VERBOSE)
        elif f_result == FResult.FAILURE:
            self.v_logger.logo(
                "{} failed validation with error message: {}".format(
                    file_name, message, LEVEL.VERBOSE
                )
            )
        elif f_result == FResult.ERROR:
            self.v_logger.logo(
                "{} has potential error!\nerror message:\n{}".format(
                    file_name, message, LEVEL.VERBOSE
                )
            )
            self.m_logger.logo(
                "{} has potential error!".format(file_name, message, LEVEL.INFO)
            )
        elif f_result == FResult.TIMED_OUT:
            self.v_logger.logo("{} timed out".format(file_name), LEVEL.VERBOSE)

    def apply_source_aware_prompt(self, augmentation: str) -> None:
        """Prepend source-derived constraint specification into the initial prompt.

        Safe to call multiple times: subsequent calls swap the existing spec
        instead of stacking, so the base prompt never grows unboundedly.
        """
        comment = self.wrap_in_comment(augmentation)
        if not hasattr(self, "_p1_base_prompt"):
            self._p1_base_prompt = self.initial_prompt
        self.initial_prompt = comment + "\n" + self._p1_base_prompt
        self.prompt = self.initial_prompt

    def validate_all(self):
        for fuzz_output in track(
            glob.glob(self.folder + "/*.fuzz"),
            description="Validating",
        ):
            f_result, message = self.validate_individual(fuzz_output)
            self.parse_validation_message(f_result, message, fuzz_output)
