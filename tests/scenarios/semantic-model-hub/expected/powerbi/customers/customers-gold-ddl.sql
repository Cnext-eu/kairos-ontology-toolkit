-- Gold data product: dimensional-powerbi-v1/1.0
-- Adapter: fabric-warehouse/1.0
-- Roles, grains, and source bindings are authored; none are inferred.
CREATE SCHEMA IF NOT EXISTS gold_party;

-- DIMENSION: dim_country
-- Silver: country@1.0.0
-- Conformed dimension owned by domain 'party'; built once there, read here.
CREATE TABLE gold_party.dim_country (
    country_sk VARCHAR(8000) NOT NULL,
    code VARCHAR(2) NULL,
    country_name VARCHAR(100) NULL,
    _source_identity_ref VARCHAR(8000) NOT NULL,
    _loaded_at DATETIME2(6) NOT NULL
);

-- DIMENSION: dim_customer
-- Silver: customer@1.0.0
-- Conformed dimension owned by domain 'party'; built once there, read here.
CREATE TABLE gold_party.dim_customer (
    customer_sk VARCHAR(8000) NOT NULL,
    customer_id VARCHAR(30) NULL,
    customer_name VARCHAR(8000) NULL,
    country_code VARCHAR(2) NULL,
    head_office_country_code VARCHAR(2) NULL,
    signed_up_on DATE NULL,
    country_country_sk VARCHAR(8000) NOT NULL,
    head_office_country_country_sk VARCHAR(8000) NOT NULL,
    _source_identity_ref VARCHAR(8000) NOT NULL,
    _loaded_at DATETIME2(6) NOT NULL
);
