{{ config(
    materialized='incremental',
    incremental_strategy='append'
) }}

WITH resolved_job_city AS (
    SELECT DISTINCT
        j.job_id,
        c.city_id
    FROM {{ source('staging', 'stg_jobs') }} s

    INNER JOIN {{ ref('platform') }} p
        ON LOWER(TRIM(s.platform))
         = LOWER(TRIM(p.platform_name))

    INNER JOIN {{ ref('job') }} j
        ON TRIM(j.platform_id) = TRIM(p.platform_id)
       AND TRIM(j.external_id) = TRIM(s.external_id)

    CROSS JOIN LATERAL UNNEST(s.city_name) AS u(city_name) -- job_id

    INNER JOIN {{ ref('city') }} c
        ON LOWER(TRIM(c.city_name::TEXT))= LOWER(TRIM(u.city_name))
    /*
    | job_id | external_id | city_name                  |
    |--------|--------------|----------------------------|
    | J1     | E1           | ['Hà Nội', 'Đà Nẵng']      |
    | J2     | E2           | ['Sài Gòn']                |
    | J3     | E3           | ['Hà Nội', 'Huế', 'Cần Thơ']|


    | job_id | external_id | u.city_name |
    |--------|--------------|-------------|
    | J1     | E1           | Hà Nội      |
    | J1     | E1           | Đà Nẵng     |
    | J2     | E2           | Sài Gòn     |
    | J3     | E3           | Hà Nội      |
    | J3     | E3           | Huế         |
    | J3     | E3           | Cần Thơ     |


    | job_id | city_id |
    |--------|---------|
    | J1     | 101     |   -- Hà Nội
    | J1     | 102     |   -- Đà Nẵng
    | J2     | 103     |   -- Sài Gòn
    | J3     | 101     |   -- Hà Nội
    | J3     | 104     |   -- Huế
    | J3     | 105     |   -- Cần Thơ

    */

    WHERE s.external_id IS NOT NULL
      AND TRIM(s.external_id) <> ''
      AND u.city_name IS NOT NULL
      AND TRIM(u.city_name) <> ''
),

new_job_city AS (
    SELECT s.*
    FROM resolved_job_city s

    {% if is_incremental() %}
    LEFT JOIN {{ this }} t
        ON t.job_id = s.job_id
       AND TRIM(t.city_id) = TRIM(s.city_id)
    WHERE t.job_id IS NULL
    {% endif %}
)

SELECT
    job_id::CHAR(35) AS job_id,
    city_id::CHAR(3) AS city_id
FROM new_job_city