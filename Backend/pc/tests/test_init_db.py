from scripts.init_db import schema_files


def test_recruitment_tables_are_only_created_for_mysql_recruitment():
    default = schema_files("mock")
    legacy = schema_files("mysql")
    assert any(path.name == "001_schema.sql" for path in default)
    assert all(path.name != "002_recruitment.sql" for path in default)
    assert legacy[:-1] == default
    assert legacy[-1].name == "002_recruitment.sql"
    assert legacy[-1].is_file()
