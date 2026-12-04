#!/usr/bin/env python3
"""
Интерактивный мастер первоначальной настройки и конфигурации
Spotify Connect + AirPlay для Яндекс Станции (Glagol API).
"""

import os
import sys
import json
import socket
import shutil
import subprocess
import time

import yandex_auth

CONFIG_PATHS = [
    "/root/config.json",
    "/mnt/usb/config.json",
    "config.json"
]

def load_existing_config():
    for p in CONFIG_PATHS:
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return json.load(f), p
            except Exception:
                pass
    return {}, None

def prompt(label, default="", hide_text=False):
    if default:
        display = f"{label} [{default}]: "
    else:
        display = f"{label}: "
    val = input(display).strip()
    return val if val else default

def check_ip_port(ip, port, timeout=3):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        res = s.connect_ex((ip, int(port)))
        s.close()
        return res == 0
    except Exception:
        return False

def print_qr(link):
    try:
        import qrcode
    except ImportError:
        return False
    try:
        qr = qrcode.QRCode(border=1)
        qr.add_data(link)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
        return True
    except Exception:
        return False


def qr_login():
    print("Откройте приложение «Яндекс» на телефоне и отсканируйте QR-код.")
    print("Пароль и cookie вводить не нужно.\n")
    try:
        session = yandex_auth.start_qr_login()
    except Exception as e:
        print(f"❌ Не удалось начать QR-вход: {e}")
        return None, None

    if not print_qr(session.link):
        print("(Для QR в терминале установите пакет qrcode: pip3 install qrcode)")
    print(f"\nСсылка для входа: {session.link}")
    print("\n⏳ Ожидание подтверждения... (Ctrl+C — отмена)")

    deadline = time.time() + 180
    failures = 0
    while time.time() < deadline:
        try:
            token = session.poll()
            failures = 0
        except Exception as e:
            failures += 1
            print(f"\n⚠️  Ошибка проверки QR-входа ({failures}/3): {e}")
            if failures >= 3:
                return None, None
            time.sleep(2)
            continue
        if token:
            print("\n✅ QR-вход подтверждён.")
            try:
                return token, yandex_auth.get_music_token(token)
            except Exception as e:
                print(f"❌ Не удалось получить music_token: {e}")
                return None, None
        print(".", end="", flush=True)
        time.sleep(2)

    print("\n❌ Время ожидания QR-входа истекло.")
    return None, None


def manual_token_login():
    print("\nМожно вставить OAuth-токен (x_token) вручную.")
    while True:
        token = input("OAuth x_token (Enter — пропустить): ").strip()
        if not token:
            return None, None
        try:
            return token, yandex_auth.get_music_token(token)
        except Exception as e:
            print(f"❌ Токен не подошёл: {e}")


def merge_devices(cloud_devices, local_devices):
    merged = {}
    for d in cloud_devices:
        dev_id = d.get("id")
        if not dev_id:
            continue
        merged[dev_id] = {
            "id": dev_id,
            "name": d.get("name") or dev_id,
            "platform": d.get("platform", ""),
            "host": None,
        }
    for d in local_devices:
        dev_id = d.get("id") or d.get("device_id")
        if not dev_id:
            continue
        item = merged.setdefault(dev_id, {
            "id": dev_id,
            "name": dev_id,
            "platform": "",
            "host": None,
        })
        item["platform"] = item.get("platform") or d.get("platform", "")
        item["host"] = d.get("host") or item.get("host")
        if item.get("name") in (None, "", dev_id):
            item["name"] = d.get("name") or item["name"]

    devices = list(merged.values())
    # Отсекаем мобильные приложения и не-аудио устройства, если есть колонки
    stations = [d for d in devices if yandex_auth.is_station_device(d)]
    return stations or devices

def get_restart_command():
    """Возвращает (argv, подсказка) для перезапуска службы на текущей системе."""
    # OpenWrt / procd
    if os.path.isfile("/etc/init.d/spotify_bridge"):
        return (
            ["/etc/init.d/spotify_bridge", "restart"],
            "/etc/init.d/spotify_bridge restart",
        )

    # Debian / Ubuntu / Raspberry Pi OS (systemd)
    systemd_unit = any(
        os.path.isfile(path)
        for path in (
            "/etc/systemd/system/alice-spotify-bridge.service",
            "/lib/systemd/system/alice-spotify-bridge.service",
            "/usr/lib/systemd/system/alice-spotify-bridge.service",
        )
    )
    if os.path.isdir("/run/systemd/system") and shutil.which("systemctl") and systemd_unit:
        return (
            ["systemctl", "restart", "soloist.service", "alice-spotify-bridge.service"],
            "sudo systemctl restart soloist.service alice-spotify-bridge.service",
        )

    return None, None


def main():
    print("=" * 65)
    print(" 🎵 Мастер настройки: Spotify Connect + AirPlay на Яндекс Станцию")
    print("=" * 65)
    print("Этот мастер поможет быстро настроить config.json и проверить")
    print("связь со всеми сервисами и колонкой.\n")

    cfg, found_path = load_existing_config()
    if found_path:
        print(f"ℹ️  Обнаружен существующий конфиг: {found_path}")
        print("   (Нажмите Enter на любом вопросе, чтобы оставить текущее значение)\n")

    yandex_cfg = cfg.get("yandex", {})
    spotify_cfg = cfg.get("spotify", {})
    server_cfg = cfg.get("server", {})
    airplay_cfg = cfg.get("airplay", {})
    audio_cfg = cfg.get("audio", {})

    # 1. Spotify
    print("-" * 65)
    print("▶️  ШАГ 1: Настройки Spotify Connect")
    print("-" * 65)
    spotify_key = prompt(
        "Spotify Developer API Key (начинается с spak_...)",
        spotify_cfg.get("api_key", "")
    )
    spotify_name = prompt(
        "Имя устройства в приложении Spotify Connect",
        spotify_cfg.get("device_name", "Alice 27")
    )

    # 2. Яндекс Авторизация (OAuth)
    print("\n" + "-" * 65)
    print("▶️  ШАГ 2: Яндекс Авторизация (QR-код, без cookie)")
    print("-" * 65)
    print("Вход выполняется через приложение «Яндекс»: пароль и cookie не нужны.")
    print("Токен сохраняется в config.json и действует долго.\n")

    x_token = yandex_cfg.get("x_token", "")
    music_token = None

    if x_token:
        print("ℹ️  Найден сохранённый OAuth-токен.")
        reuse = input("Использовать его? [Y/n]: ").strip().lower()
        if reuse in ("", "y", "yes", "д", "да"):
            try:
                music_token = yandex_auth.get_music_token(x_token)
                print("✅ Токен действителен.")
            except Exception as e:
                print(f"⚠️  Сохранённый токен не работает: {e}")
                x_token = ""
        else:
            x_token = ""

    # Однократная миграция старого Session_id (если он был в конфиге)
    if not x_token and yandex_cfg.get("session_id"):
        try:
            print("\n🔄 Найден старый Session_id — обмениваю на OAuth-токен...")
            x_token = yandex_auth.exchange_session_id(yandex_cfg["session_id"])
            music_token = yandex_auth.get_music_token(x_token)
            print("✅ Session_id успешно заменён на OAuth-токен.")
        except Exception as e:
            print(f"⚠️  Не удалось мигрировать Session_id: {e}")
            x_token = ""

    if not x_token:
        x_token, music_token = qr_login()

    if not x_token:
        print("\nQR-вход не удался. Можно ввести OAuth x_token вручную.")
        x_token, music_token = manual_token_login()

    if not x_token or not music_token:
        print("❌ Ошибка: без авторизации Яндекс настройка невозможна.")
        sys.exit(1)

    print("\n🔄 Поиск колонок в локальной сети и облаке...")
    local_devices = yandex_auth.discover_local_speakers(timeout=4.0)
    try:
        cloud_devices = yandex_auth.list_devices(music_token)
    except Exception as e:
        print(f"⚠️  Облачный список устройств недоступен: {e}")
        cloud_devices = []

    devices = merge_devices(cloud_devices, local_devices)

    selected_id = yandex_cfg.get("device_id", "")
    selected_platform = yandex_cfg.get("platform", "yandexmini_2")
    selected_host = None

    if devices:
        print(f"✅ Найдено устройств с Алисой: {len(devices)}")
        print("\nВыберите вашу Яндекс Станцию:")
        for idx, d in enumerate(devices, 1):
            name = d.get("name", "Колонка")
            dev_id = d.get("id", "")
            platform = d.get("platform", "")
            host = d.get("host") or ""
            is_current = " (текущая)" if dev_id == selected_id else ""
            extra = f"  |  IP: {host}" if host else ""
            print(f"  [{idx}] {name}  |  Модель: {platform}  |  ID: {dev_id}{extra}{is_current}")

        while True:
            choice = input(f"\nВведите номер устройства [1-{len(devices)}] или нажмите Enter: ").strip()
            if not choice and selected_id:
                print(f"-> Оставлено текущее: ID {selected_id}")
                for d in devices:
                    if d.get("id") == selected_id:
                        selected_host = d.get("host")
                        selected_platform = d.get("platform") or selected_platform
                        break
                break
            try:
                n = int(choice)
                if 1 <= n <= len(devices):
                    chosen = devices[n - 1]
                    selected_id = chosen.get("id")
                    selected_platform = chosen.get("platform") or selected_platform
                    selected_host = chosen.get("host")
                    print(f"-> Выбрано: {chosen.get('name')} (ID: {selected_id}, Модель: {selected_platform})")
                    break
                else:
                    print("Неверный номер, попробуйте снова.")
            except ValueError:
                print("Введите число.")
    else:
        print("⚠️  Не удалось получить список устройств автоматически.")
        selected_id = prompt("Введите Device ID вручную", selected_id)
        selected_platform = prompt("Введите Platform вручную (например yandexmini_2)", selected_platform)

    # 3. Station IP
    print("\n" + "-" * 65)
    print("▶️  ШАГ 3: Локальный IP-адрес Яндекс Станции")
    print("-" * 65)
    station_ip = prompt(
        "Локальный IP-адрес Станции в вашей Wi-Fi сети",
        selected_host or yandex_cfg.get("station_ip", "192.168.1.102")
    )

    # ПРЕДУПРЕЖДЕНИЕ О СТАТИЧЕСКОМ IP
    print("\n" + "!" * 65)
    print("⚠️  ВНИМАНИЕ! ВАЖНОЕ ТРЕБОВАНИЕ К СЕТИ:")
    print(f"   IP-адрес {station_ip} должен быть СТАТИЧЕСКИМ!")
    print("   Обязательно зайдите в настройки вашего роутера:")
    print("   Сеть (Network) -> DHCP -> Привязка IP к MAC-адресу (Static Lease).")
    print("   Если роутер со временем выдаст колонке другой IP — воспроизведение")
    print("   остановится и потребуется менять IP в настройках!")
    print("!" * 65)

    print(f"\n🔄 Проверка связи с колонкой {station_ip}:1961...")
    if check_ip_port(station_ip, 1961, timeout=3):
        print(f"✅ Успешно! Порт 1961 (Glagol API) на {station_ip} отвечает. Колонка в сети.")
    else:
        print(f"⚠️  Предупреждение: порт 1961 на {station_ip} не ответил за 3 сек.")
        print("   Проверьте, включена ли колонка в розетку и подключена ли к Wi-Fi.")

    # 4. Сборка нового config.json
    new_config = {
        "spotify": {
            "device_name": spotify_name,
            "api_key": spotify_key
        },
        "yandex": {
            "x_token": x_token,
            "station_ip": station_ip,
            "device_id": selected_id,
            "platform": selected_platform
        },
        "server": {
            "stream_host": server_cfg.get("stream_host", "auto"),
            "http_port": int(server_cfg.get("http_port", 8888)),
            "soloist_ws": server_cfg.get("soloist_ws", "ws://127.0.0.1:9090")
        },
        "airplay": {
            "audio_fifo": airplay_cfg.get("audio_fifo", "/tmp/shairport-sync-audio"),
            "meta_fifo": airplay_cfg.get("meta_fifo", "/tmp/shairport-sync-metadata")
        },
        "audio": {
            "pause_debounce_sec": float(audio_cfg.get("pause_debounce_sec", 0.35))
        }
    }

    # 5. Сохранение
    print("\n" + "-" * 65)
    print("▶️  ШАГ 4: Сохранение настроек")
    print("-" * 65)

    save_targets = ["/root/config.json", "/mnt/usb/config.json"]
    saved_any = False
    for target in save_targets:
        target_dir = os.path.dirname(target)
        if os.path.isdir(target_dir):
            try:
                with open(target, "w", encoding="utf-8") as f:
                    json.dump(new_config, f, indent=2, ensure_ascii=False)
                try:
                    os.chmod(target, 0o600)
                except OSError:
                    pass
                print(f"✅ Конфигурация сохранена в: {target}")
                saved_any = True
            except Exception as e:
                print(f"❌ Ошибка записи в {target}: {e}")

    if not saved_any:
        # Fallback to current directory
        with open("config.json", "w", encoding="utf-8") as f:
            json.dump(new_config, f, indent=2, ensure_ascii=False)
        print("✅ Конфигурация сохранена в текущую папку: config.json")

    # 6. Обновление run_soloist.sh
    soloist_script = "/root/run_soloist.sh"
    if os.path.isfile(soloist_script):
        try:
            content = f'''#!/bin/bash
export HOME=/root
exec /usr/local/bin/soloist -n "{spotify_name}" -k "{spotify_key}" -D /root/soloist_data -C /root/soloist_cache -w 127.0.0.1:9090 -v
'''
            with open(soloist_script, "w", encoding="utf-8") as f:
                f.write(content)
            os.chmod(soloist_script, 0o755)
            print(f"✅ Обновлен скрипт запуска Spotify Connect: {soloist_script}")
        except Exception as e:
            print(f"⚠️  Не удалось обновить {soloist_script}: {e}")

    # 7. Предложение перезапуска
    print("\n" + "=" * 65)
    print("🎉 Настройка успешно завершена!")
    print("=" * 65)

    ans = input("\nПерезапустить сервис прямо сейчас для применения? [Y/n]: ").strip().lower()
    if ans in ("", "y", "yes", "д", "да"):
        print("\n🔄 Перезапуск службы...")
        cmd, hint = get_restart_command()
        if not cmd:
            print("ℹ️  Не удалось определить способ перезапуска (chroot/нестандартная система).")
            print("   Выполните вручную на хосте:")
            print("     OpenWrt: /etc/init.d/spotify_bridge restart")
            print("     Debian:  sudo systemctl restart soloist.service alice-spotify-bridge.service")
        else:
            try:
                result = subprocess.run(cmd, check=False)
            except Exception as e:
                print(f"⚠️  Не удалось перезапустить автоматически: {e}")
                print(f"   Выполните вручную: {hint}")
            else:
                if result.returncode == 0:
                    print("✅ Служба перезапущена! Проверьте звук.")
                else:
                    print(f"⚠️  Команда завершилась с кодом {result.returncode}.")
                    print(f"   Выполните вручную: {hint}")
    else:
        print("\nДля применения настроек выполните вручную:")
        print("  OpenWrt: /etc/init.d/spotify_bridge restart")
        print("  Debian:  sudo systemctl restart soloist.service alice-spotify-bridge.service")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\nНастройка отменена пользователем.")
        sys.exit(0)
