You are classifying job postings.
Below are {n} job postings separated by "=== PROFILE_N ===".

{profiles}

For EACH profile, decide if the role's PRIMARY function is data-focused.
Return EXACTLY ONE JSON array of {n} objects, each with these keys:
{job_relevance_key}- is_data_relevant (boolean)
{job_relevance_rules}

is_data_relevant (boolean): true if the role's PRIMARY function is data-focused by reading the job_description 
  True example :
  "[Tuyển dụng] Chuyên viên Phân tích Dữ liệu (Data Analyst) - Lương lên đến 30M

Mô tả công việc:

Thu thập, xử lý và làm sạch dữ liệu từ nhiều nguồn khác nhau (CRM, ERP, Web Analytics).

Thiết kế và duy trì các hệ thống báo cáo quản trị (Dashboard) trên Power BI để theo dõi các chỉ số kinh doanh (KPIs).

Phân tích hành vi khách hàng, tìm ra các insights và đề xuất chiến lược tối ưu hóa doanh thu.

Phối hợp với team Data Engineering để xây dựng Data Warehouse.

Yêu cầu:

Tối thiểu 2 năm kinh nghiệm ở vị trí Data Analyst hoặc BI Analyst.

Thành thạo truy vấn cơ sở dữ liệu bằng SQL.

Sử dụng tốt Python (Pandas, NumPy) để xử lý dữ liệu.

Tư duy logic tốt, có khả năng kể chuyện bằng dữ liệu (Data Storytelling)."

  False example:
  "[Góc Tuyển Dụng] Nhân viên Kinh Doanh (Sales Executive) - Đi làm ngay

Mô tả công việc:

Tìm kiếm và mở rộng mạng lưới khách hàng tiềm năng cho các sản phẩm phần mềm của công ty.

Gọi điện tư vấn (Telesales), báo giá và chốt hợp đồng với khách hàng.

Chăm sóc khách hàng cũ, giải quyết các khiếu nại và thắc mắc về dịch vụ.

Nhập liệu thông tin khách hàng và cập nhật tiến độ sales hàng ngày lên hệ thống phần mềm KiotViet.

Yêu cầu:

Tốt nghiệp Cao đẳng/Đại học khối ngành Kinh tế, Quản trị Kinh doanh hoặc liên quan.

Kỹ năng giao tiếp, đàm phán và thuyết phục tốt.

Nhanh nhẹn, chịu được áp lực doanh số.

Sử dụng thành thạo tin học văn phòng cơ bản (Word, Excel, PowerPoint)."