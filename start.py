"""YouTube Script Writer — Launcher"""
import os, sys, json, subprocess

def cls():
    os.system("cls" if os.name == "nt" else "clear")

def main():
    base = os.path.dirname(os.path.abspath(__file__))
    os.chdir(base)
    gen = os.path.join(base, "generate_script.py")
    channels_dir = os.path.join(base, "channels")

    # Создаём папку channels если её нет
    os.makedirs(channels_dir, exist_ok=True)

    while True:
        cls()
        print()
        print("  ========================================")
        print("       YouTube Script Writer")
        print("  ========================================")
        print()

        api_key = os.environ.get("KIE_API_KEY", "")
        if api_key:
            masked = api_key[:6] + "..." + api_key[-4:]
            print(f"  API: {masked} (Kie.ai)")
        else:
            print("  API: НЕ НАЙДЕН!")
            print("  Добавь KIE_API_KEY через sysdm.cpl")
        print()

        print("  Выбери канал:")
        print()

        channels = []
        skip = {"__pycache__", ".git"}
        for d in sorted(os.listdir(channels_dir)):
            full = os.path.join(channels_dir, d)
            if os.path.isdir(full) and d not in skip and not d.startswith("."):
                if os.path.exists(os.path.join(full, "role.txt")):
                    channels.append(d)

        if not channels:
            print("    Каналов нет!")
            print()
            print("    Создай папку внутри channels/ и положи туда role.txt")
            print("    Пример: channels/mystery_history/role.txt")
            print()
            input("  Нажми Enter...")
            break

        for i, ch in enumerate(channels, 1):
            ch_dir = os.path.join(channels_dir, ch)
            has_info = os.path.exists(os.path.join(ch_dir, "info.txt"))

            examples_dir = os.path.join(ch_dir, "examples")
            n_examples = 0
            if os.path.isdir(examples_dir):
                n_examples = len([f for f in os.listdir(examples_dir) if f.endswith(".txt")])

            scripts_dir = os.path.join(ch_dir, "scripts")
            n_scripts = 0
            if os.path.isdir(scripts_dir):
                n_scripts = len([f for f in os.listdir(scripts_dir) if f.endswith(".txt")])

            extra = []
            if has_info:
                extra.append("info")
            if n_examples:
                extra.append(f"{n_examples} примеров")
            if n_scripts:
                extra.append(f"{n_scripts} сценариев")

            suffix = f"  ({', '.join(extra)})" if extra else ""
            print(f"    [{i}] {ch}{suffix}")

        print()
        print("    [0] Выход")
        print()

        try:
            n = int(input("  Канал: "))
        except (ValueError, EOFError):
            continue
        if n == 0:
            break
        if n < 1 or n > len(channels):
            continue

        channel = channels[n - 1]

        while True:
            cls()
            print()
            print("  ========================================")
            print(f"  Канал: {channel}")
            print("  ========================================")
            print()

            ch_dir = os.path.join(channels_dir, channel)

            has_role = os.path.exists(os.path.join(ch_dir, "role.txt"))
            has_info = os.path.exists(os.path.join(ch_dir, "info.txt"))
            has_settings = os.path.exists(os.path.join(ch_dir, "settings.json"))

            examples_dir = os.path.join(ch_dir, "examples")
            n_examples = 0
            if os.path.isdir(examples_dir):
                n_examples = len([f for f in os.listdir(examples_dir) if f.endswith(".txt")])

            scripts_dir = os.path.join(ch_dir, "scripts")
            n_scripts = 0
            if os.path.isdir(scripts_dir):
                n_scripts = len([f for f in os.listdir(scripts_dir) if f.endswith(".txt")])

            print(f"  {'[OK]' if has_role else '[!!]'} role.txt        {'найден' if has_role else '- НЕ НАЙДЕН'}")
            print(f"  {'[OK]' if has_info else '[--]'} info.txt        {'найден' if has_info else '- нет'}")
            print(f"  [ii] Примеры:          {n_examples} шт")
            print(f"  {'[OK]' if has_settings else '[--]'} settings.json   {'найден' if has_settings else '- нет'}")
            print(f"  [ii] Готовых сценариев: {n_scripts}")
            print()
            print("  Что делать?")
            print()
            print("    [1] Написать сценарий")
            print("    [2] Предпросмотр промпта")
            print("    [3] Посмотреть готовые сценарии")
            print("    [4] Открыть папку канала")
            print()
            print("    [0] Назад")
            print()

            try:
                act = int(input("  Действие: "))
            except (ValueError, EOFError):
                continue
            if act == 0:
                break

            if act == 1:
                if not has_role:
                    print("\n  role.txt не найден!")
                    input("\n  Нажми Enter...")
                    continue

                if not api_key:
                    print("\n  KIE_API_KEY не установлен!")
                    print("  Добавь через sysdm.cpl")
                    input("\n  Нажми Enter...")
                    continue

                print()
                topic = input("  Тема сценария: ").strip()
                if not topic:
                    continue

                default_words = 2500
                if has_settings:
                    try:
                        with open(os.path.join(ch_dir, "settings.json"), "r", encoding="utf-8") as f:
                            s = json.load(f)
                            default_words = s.get("word_count", 2500)
                    except:
                        pass

                words_input = input(f"  Кол-во слов [{default_words}]: ").strip()
                if words_input:
                    try:
                        word_count = int(words_input)
                    except ValueError:
                        word_count = default_words
                else:
                    word_count = default_words

                cmd = [sys.executable, gen, "-c", channel, "-t", topic, "-w", str(word_count)]

                print()
                subprocess.run(cmd)
                print()
                input("  Нажми Enter...")

            elif act == 2:
                if not has_role:
                    print("\n  role.txt не найден!")
                    input("\n  Нажми Enter...")
                    continue

                print()
                topic = input("  Тема (для предпросмотра): ").strip()
                if not topic:
                    topic = "ТЕСТОВАЯ ТЕМА"

                cmd = [sys.executable, gen, "-c", channel, "-t", topic, "--preview"]

                print()
                subprocess.run(cmd)
                print()
                input("  Нажми Enter...")

            elif act == 3:
                if n_scripts == 0:
                    print("\n  Сценариев пока нет.")
                    input("\n  Нажми Enter...")
                    continue

                scripts = sorted([f for f in os.listdir(scripts_dir) if f.endswith(".txt")], reverse=True)
                cls()
                print()
                print(f"  Сценарии канала '{channel}':")
                print()
                for i, fname in enumerate(scripts[:20], 1):
                    fpath = os.path.join(scripts_dir, fname)
                    size_kb = os.path.getsize(fpath) // 1024
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            wc = len(f.read().split())
                    except:
                        wc = "?"
                    print(f"    [{i:2d}] {fname}  ({wc} слов, {size_kb} КБ)")

                if len(scripts) > 20:
                    print(f"\n    ... и ещё {len(scripts) - 20}")

                print()
                input("  Нажми Enter...")

            elif act == 4:
                if os.name == "nt":
                    os.startfile(ch_dir)
                elif sys.platform == "darwin":
                    subprocess.run(["open", ch_dir])
                else:
                    subprocess.run(["xdg-open", ch_dir])


if __name__ == "__main__":
    main()
