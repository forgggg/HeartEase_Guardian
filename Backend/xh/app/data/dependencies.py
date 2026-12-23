from app.authorization import AnyStudentAuthorization, MockIdentityAuthorization
from app.config import Settings
from app.data.excel_source import ExcelAcademicDataSource
from app.data.fallback_source import FallbackAcademicDataSource
from app.data.mock_source import MockAcademicDataSource


def academic_source(current: Settings, *, snapshot: bool = False) -> FallbackAcademicDataSource:
    mock = MockAcademicDataSource(current.data_file, snapshot=snapshot)
    authorization = AnyStudentAuthorization(MockIdentityAuthorization(current.mock_identity_file), mock)
    primary = mock if current.academic_data_mode == "mock" else ExcelAcademicDataSource(current.academic_excel_dir)
    return FallbackAcademicDataSource(primary, mock, authorization)
