"""Create a neutral spreadsheet suite for trying the public runner."""

from pathlib import Path

from openpyxl import Workbook


def main() -> None:
    output = Path(__file__).with_name("example_mobile_suite.xlsx")
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Example"
    sheet.append(["Sequence", "Operation", "Observation point", "Expected observation"])
    sheet.append([1, "Open the Android Settings app", "Settings home screen", "The Settings title is visible"])
    sheet.append([2, "Open About phone", "Device information screen", "Device information is displayed"])
    workbook.save(output)
    print(output)


if __name__ == "__main__":
    main()
