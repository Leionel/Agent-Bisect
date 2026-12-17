"""Optional desktop cross-check. Only isolated, numeric formula copies reach Excel."""
import gc
from contextlib import contextmanager, suppress

from .judge import calculate


class Excel:
    def __init__(self, sheet):
        self.sheet = sheet
        self.reads = 0
        self.version = str(sheet.Application.Version)

    def recalculate(self, formula, row, pairs):
        # Validate the exact grammar before making any COM call with file content.
        calculate(formula, row, pairs[0])
        if "$" in formula or " " in formula:
            raise ValueError("Only relative cell references are supported for fill-down")
        last = row + len(pairs) - 1
        self.sheet.Range(f"C{row}:D{last}").Value = tuple(map(tuple, pairs))
        values = self.sheet.Range(f"B{row}:B{last}")
        self.sheet.Range(f"B{row}").Formula = "=" + formula
        if len(pairs) > 1:
            values.FillDown()
        values.Calculate()
        self.reads += len(pairs)
        return [r[0] for r in values.Value] if len(pairs) > 1 else [values.Value]


@contextmanager
def engine(enabled):
    if not enabled:
        yield None
        return
    try:
        import pythoncom
        import win32com.client
    except ImportError as e:
        raise ValueError("Desktop Excel and pywin32 are required for --excel") from e
    pythoncom.CoInitialize()
    app = book = calc = None
    try:
        app = win32com.client.DispatchEx("Excel.Application")
        app.Visible = False
        app.DisplayAlerts = False
        app.EnableEvents = False
        app.AutomationSecurity = 3
        book = app.Workbooks.Add()
        calc = Excel(book.Worksheets(1))
        yield calc
    except pythoncom.com_error as exc:
        raise RuntimeError("Excel recalculation failed") from exc
    finally:
        if calc is not None:
            calc.sheet = None
        with suppress(pythoncom.com_error, AttributeError):
            book.Close(False)
        with suppress(pythoncom.com_error, AttributeError):
            app.Quit()
        calc = book = app = None
        gc.collect()
        pythoncom.CoUninitialize()
