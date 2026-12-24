-- 仅供 RECRUITMENT_BACKEND=mysql 的旧招聘数据源。知识库方案无需执行。
CREATE TABLE IF NOT EXISTS recruitment_company (
  company_id           VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
  name                 VARCHAR(255) NOT NULL,
  type                 VARCHAR(64) NOT NULL,
  industry_id          VARCHAR(64) NOT NULL,
  headquarters_city_id VARCHAR(64) NOT NULL,
  description          TEXT NOT NULL,
  source_kind          VARCHAR(32) NOT NULL,
  source_record_id     VARCHAR(128) NOT NULL,
  PRIMARY KEY (company_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS recruitment_job (
  job_id           VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
  company_id       VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
  role_id          VARCHAR(64) NOT NULL,
  title            VARCHAR(255) NOT NULL,
  city_id          VARCHAR(64) NOT NULL,
  headcount        INT NOT NULL,
  duties           JSON NOT NULL,
  min_degree_id    VARCHAR(32),
  minimum_gpa      DECIMAL(3,2),
  preferred_gpa    DECIMAL(3,2),
  published_on     DATE NOT NULL,
  closes_on        DATE NOT NULL,
  status           VARCHAR(16) NOT NULL,
  apply_url        VARCHAR(2048),
  source_kind      VARCHAR(32) NOT NULL,
  source_record_id VARCHAR(128) NOT NULL,
  PRIMARY KEY (job_id),
  KEY idx_recruitment_job_role (role_id, job_id),
  KEY idx_recruitment_job_company (company_id),
  CONSTRAINT fk_recruitment_job_company FOREIGN KEY (company_id)
    REFERENCES recruitment_company (company_id),
  CONSTRAINT ck_recruitment_headcount CHECK (headcount > 0),
  CONSTRAINT ck_recruitment_dates CHECK (published_on <= closes_on),
  CONSTRAINT ck_recruitment_status CHECK (status IN ('open', 'closed')),
  CONSTRAINT ck_recruitment_degree CHECK (min_degree_id IN ('bachelor', 'master')),
  CONSTRAINT ck_recruitment_min_gpa CHECK (minimum_gpa BETWEEN 0 AND 4),
  CONSTRAINT ck_recruitment_preferred_gpa CHECK (preferred_gpa BETWEEN 0 AND 4)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS recruitment_job_rule (
  job_id    VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
  rule_type VARCHAR(40) NOT NULL,
  `value`   VARCHAR(64) NOT NULL,
  PRIMARY KEY (job_id, rule_type, `value`),
  CONSTRAINT fk_recruitment_rule_job FOREIGN KEY (job_id)
    REFERENCES recruitment_job (job_id) ON DELETE CASCADE,
  CONSTRAINT ck_recruitment_rule_type CHECK (rule_type IN (
    'major_ids', 'graduation_years', 'required_skill_ids', 'required_certificate_ids',
    'preferred_skill_ids', 'preferred_certificate_ids', 'preferred_experience_tags'
  ))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
