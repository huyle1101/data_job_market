{{ config(
    materialized='incremental',
    unique_key='company_id'
) }}

WITH source_company AS (
    SELECT
        CAST(
            p.platform_id
            || MD5(
                COALESCE(
                    NULLIF(TRIM(s.external_company_id), ''),
                    LOWER(TRIM(s.company_name))
                )
            )
            AS CHAR(35)
        ) AS company_id,
        TRIM(s.company_name) AS company_name,
        NULLIF(TRIM(s.external_company_id), '') AS external_company_id,
        NULLIF(TRIM(s.company_logo_url), '') AS company_logo_url,
        p.platform_id,

        ROW_NUMBER() OVER (
            PARTITION BY
                p.platform_id,
                COALESCE(
                    NULLIF(TRIM(s.external_company_id), ''),
                    LOWER(TRIM(s.company_name))
                )
            ORDER BY
                (NULLIF(TRIM(s.company_logo_url), '') IS NOT NULL) DESC,
                s.inserted_at DESC,
                s.staging_id DESC
        ) AS row_num

    FROM {{ source('staging', 'stg_jobs') }} s
    INNER JOIN {{ ref('platform') }} p
    ON LOWER(TRIM(s.platform)) = LOWER(TRIM(p.platform_name))
    WHERE s.company_name IS NOT NULL
    AND TRIM(s.company_name) <> ''
),

deduplicated_company AS (
    SELECT
        company_id,
        company_name,
        external_company_id,
        company_logo_url,
        platform_id
    FROM source_company
    WHERE row_num = 1
),

changed_company AS (
    SELECT s.*
    FROM deduplicated_company s -- source

    {% if is_incremental() %}
    LEFT JOIN {{ this }} t
        ON s.company_id = t.company_id
    WHERE t.company_id IS NULL -- new records

    --changed records
       OR t.company_name IS DISTINCT FROM s.company_name -- IS DISTINCT FROM is used to handle NULL values correctly
       OR t.external_company_id IS DISTINCT FROM s.external_company_id
       OR t.company_logo_url IS DISTINCT FROM s.company_logo_url
       OR t.platform_id IS DISTINCT FROM s.platform_id
    {% endif %}
)

SELECT
    company_id::CHAR(35),
    company_name::VARCHAR(200),
    external_company_id::VARCHAR(100),
    company_logo_url::VARCHAR(500),
    platform_id::CHAR(3)
FROM changed_company