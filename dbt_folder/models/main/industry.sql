{{ config(
    materialized='incremental',
    unique_key=['industry_name', 'industry_category'] 
) }}

-- unique key defines a single unique record for the current incremental model, upserting new records based on it

-- new records from the source to be built
WITH source_industry AS (
    SELECT DISTINCT
        TRIM(industry) AS industry_name,
        TRIM(industry_category) AS industry_category
    FROM {{ source('staging', 'stg_jobs') }}
    WHERE industry IS NOT NULL AND industry_category IS NOT NULL
),

new_industry AS (
    SELECT s.*
    FROM source_industry s

    {% if is_incremental() %} -- if materialization is incremental, only select new records that are not already in the target model
    LEFT JOIN {{ this }} t -- this = already existing records in the target table
        ON LOWER(TRIM(t.industry_name)) = LOWER(s.industry_name)
        AND LOWER(TRIM(t.industry_category::TEXT)) = LOWER(s.industry_category)
    WHERE t.industry_id IS NULL
    {% endif %}
),

numbered_industry AS (
    SELECT
        CAST(
            {% if is_incremental() %}
            COALESCE((SELECT MAX(industry_id) FROM {{ this }}), 0) -- if incremental, get the max industry_if from the existing table, add ROW_NUMBER() of new records to it to generate new ids
            {% else %}
            0
            {% endif %}
            + ROW_NUMBER() OVER (ORDER BY LOWER(industry_name))
            AS INTEGER
        ) AS industry_id,
        industry_name,
        industry_category
    FROM new_industry
)

SELECT
    industry_id::INT,
    industry_name::VARCHAR(200),
    industry_category::VARCHAR(200)
FROM numbered_industry