import pytest
from inventory import StockError, load_stock, reserve


def test_load_stock(tmp_path):
    path = tmp_path / "stock.csv"
    path.write_text("mug,4\npen, 10\n", encoding="utf-8")
    assert load_stock(path) == {"mug": 4, "pen": 10}


def test_load_stock_refuses_a_bad_row(tmp_path):
    path = tmp_path / "stock.csv"
    path.write_text("mug,four\n", encoding="utf-8")
    with pytest.raises(StockError):
        load_stock(path)


def test_reserve_takes_from_stock():
    stock = {"mug": 4}
    reserve(stock, "mug", 3)
    assert stock == {"mug": 1}


def test_reserve_refuses_more_than_there_is():
    with pytest.raises(StockError):
        reserve({"mug": 1}, "mug", 2)
