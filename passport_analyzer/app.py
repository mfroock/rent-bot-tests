import argparse
import json
import sys
from pathlib import Path
from document_processing import Pipeline


def main():
    parser = argparse.ArgumentParser(
        description="CLI-утилита для распознавания паспорта РФ через RussianDocsOCR"
    )
    parser.add_argument(
        "image_path",
        type=str,
        help="Путь к фотографии или скану паспорта (JPG, PNG)",
    )
    parser.add_argument(
        "--mode",
        type=str,
        choices=["accurate", "fast"],
        default="accurate",
        help="Режим точности модели: accurate (по умолчанию) или fast",
    )
    args = parser.parse_args()

    img_file = Path(args.image_path)
    if not img_file.exists():
        print(f"Ошибка: файл '{img_file}' не найден.", file=sys.stderr)
        sys.exit(1)

    print("Загрузка моделей и распознавание...", file=sys.stderr)

    # Инициализируем пайплайн (device=None автоматически выберет GPU, если доступен, иначе CPU)
    pipeline = Pipeline(device=None, ocr=args.mode)

    # Обрабатываем изображение
    result = pipeline.process_img(str(img_file))

    # Формируем удобный вывод
    output = {
        "document_type": result.doctype,
        "fields": result.ocr or {},
        "quality": result.quality,
        "processing_time_sec": round(result.timings.get("total", 0), 2),
    }

    # Печатаем красивый JSON с поддержкой кириллицы
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
