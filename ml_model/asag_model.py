import os
import sys

# --- FIX: FORCE OFFLINE MODE ---
os.environ['HF_HUB_OFFLINE'] = '1' 

import pandas as pd
from sentence_transformers import SentenceTransformer, util
from keybert import KeyBERT
from thefuzz import fuzz
import numpy as np

# --- 1. PRE-PROCESSING: MERGE 3 FILES ---

def preprocess_and_merge(question_file, ref_file, student_file):
    print("Preprocessing and merging files...")
    try:
        df_q = pd.read_excel(question_file) if question_file.endswith('.xlsx') else pd.read_csv(question_file)
        df_ref = pd.read_excel(ref_file) if ref_file.endswith('.xlsx') else pd.read_csv(ref_file)
        
        if student_file.endswith('.csv'):
            df_std = pd.read_csv(student_file)
        else:
            df_std = pd.read_excel(student_file)
            
    except Exception as e:
        print(f"Error reading input files: {e}")
        return None

    # --- Map Questions to References by ROW ORDER ---
    try:
        questions_list = df_q.iloc[:, 0].astype(str).str.strip().tolist()
        references_list = df_ref.iloc[:, 0].astype(str).str.strip().tolist()
    except IndexError:
        print("Error: Questions or Reference file is empty/invalid.")
        return None

    if len(questions_list) != len(references_list):
        print(f"Warning: Mismatch! Found {len(questions_list)} questions but {len(references_list)} references.")

    ref_lookup = dict(zip(questions_list, references_list))
    print(f"Successfully mapped {len(ref_lookup)} Q&A pairs.")
    
    # --- Process Student Answers ---
    processed_rows = []
    
    # FIX: Prioritize meaningful ID columns. IGNORE Timestamp.
    possible_id_cols = ['Name', 'Student Name', 'Email', 'Email Address', 'Roll Number', 'Student ID']
    
    # Find the best ID column
    id_col = next((col for col in df_std.columns if col in possible_id_cols), None)
    
    # If no specific ID found, check if first column is NOT timestamp
    if not id_col:
        first_col = df_std.columns[0]
        if 'timestamp' not in first_col.lower():
            id_col = first_col
        else:
            # If first col IS timestamp, try second column
            if len(df_std.columns) > 1:
                id_col = df_std.columns[1]

    for index, row in df_std.iterrows():
        # Get Student ID or fallback to "Student_1"
        student_id = str(row[id_col]) if id_col else f"Student_{index+1}"
        
        for col in df_std.columns:
            clean_col = str(col).strip()
            # Skip Timestamp column explicitly during question matching
            if 'timestamp' in clean_col.lower():
                continue

            if clean_col in ref_lookup:
                processed_rows.append({
                    'Student ID': student_id,
                    'Question': clean_col,
                    'Student Answer': str(row[col]),
                    'Reference Answer': ref_lookup[clean_col]
                })

    if not processed_rows:
        print("Merge failed. No matching questions found.")
        return None
        
    return pd.DataFrame(processed_rows)


# --- 2. MAIN LOGIC START ---

if len(sys.argv) < 4:
    print("Error: Expected 3 file paths")
    sys.exit(1)

q_path, ref_path, std_path = sys.argv[1], sys.argv[2], sys.argv[3]
df = preprocess_and_merge(q_path, ref_path, std_path)

if df is None or df.empty:
    print("Error: Dataset is empty after merging.")
    sys.exit(1)

print("Dataset merged. Loading models...")
sbert_model = SentenceTransformer('all-MiniLM-L6-v2')
kw_model = KeyBERT(model=sbert_model)
print("Models loaded.")

# --- 3. GRADING & FEEDBACK LOGIC ---

def clean_text(text):
    """Clean and normalize text for comparison"""
    if isinstance(text, str): 
        return text.lower().strip()
    return str(text).lower().strip()


def is_empty_answer(text):
    """Check if answer is empty or just whitespace"""
    cleaned = text.strip()
    return len(cleaned) == 0 or cleaned.lower() in ['na', 'n/a', 'none', '-']


def assign_grade(score):
    """Convert numerical score to grade (0-5)"""
    if score >= 0.80: return 5
    elif score >= 0.70: return 4
    elif score >= 0.60: return 3
    elif score >= 0.45: return 2
    elif score >= 0.35: return 1
    else: return 0


def normalize_by_length(score, student_ans, ref_ans):
    """
    Penalize answers that are significantly shorter than expected.
    Prevents students from getting high scores with minimal effort.
    """
    # Calculate length ratio (student answer vs reference answer)
    len_ratio = len(student_ans.split()) / max(len(ref_ans.split()), 1)
    
    # Apply penalties based on how short the answer is
    if len_ratio < 0.2:  # Extremely short (< 20% of expected)
        return score * 0.6  # Heavy penalty (40% reduction)
    elif len_ratio < 0.3:  # Very short (< 30% of expected)
        return score * 0.8  # Moderate penalty (20% reduction)
    elif len_ratio < 0.5:  # Somewhat short (< 50% of expected)
        return score * 0.9  # Light penalty (10% reduction)
    
    # Adequate length or longer - no penalty
    return score


def check_negation_mismatch(student_ans, ref_ans):
    """
    Detect if student answer contradicts reference through negation.
    Returns penalty multiplier (1.0 = no penalty, 0.75 = penalty applied)
    """
    NEGATIONS = [
        "not", "never", "no", "doesn't", "don't", "cannot", "can't", 
        "without", "lack", "absence", "fails to", "unable", "neither", "nor"
    ]
    
    # Normalize punctuation to spaces (So "not." becomes "not ")
    for char in [".", ",", "!", "?", ";", ":"]:
        student_ans = student_ans.replace(char, " ")
        ref_ans = ref_ans.replace(char, " ")

    # Add padding for word boundaries
    student_padded = f" {student_ans.lower()} "
    ref_padded = f" {ref_ans.lower()} "
    
    # Check for negation presence using word boundaries
    student_has_neg = any(f" {neg} " in student_padded for neg in NEGATIONS)
    ref_has_neg = any(f" {neg} " in ref_padded for neg in NEGATIONS)
    
    # Penalty if negation patterns differ (likely contradiction)
    if student_has_neg != ref_has_neg:
        return 0.75  # 25% penalty
    
    return 1.0  # No penalty


def generate_natural_feedback(grade, missed_keywords, is_short=False, has_negation_issue=False):
    """Generate human-like feedback based on grade and analysis."""
    if grade == 5:
        return "Excellent work! Your answer is comprehensive and accurate."
    
    elif grade == 4:
        if has_negation_issue:
            return "Good overall, but please verify your understanding - there may be a contradiction in your answer."
        elif is_short:
            return "Good answer, but consider providing more detail to fully demonstrate your understanding."
        elif not missed_keywords:
            return "Very good answer. You captured the main points well."
        else:
            return f"Good answer, but you missed a few key details like: {', '.join(missed_keywords[:2])}."
    
    elif grade == 3:
        if has_negation_issue:
            return "You seem to have the basic idea, but there's a contradiction in your answer. Please review the concepts."
        elif is_short:
            return f"You're on the right track, but your answer is too brief. Expand on concepts like: {', '.join(missed_keywords[:3])}."
        elif missed_keywords:
            return f"You have a general understanding, but missed important concepts: {', '.join(missed_keywords[:3])}."
        else:
            return "Average response. Try to be more specific and detailed next time."
    
    elif grade == 2:
        if has_negation_issue:
            return "Your answer contains contradictions. Please carefully review the core concepts."
        elif is_short:
            return "Your answer is too brief and lacks important details. Please provide a more thorough explanation."
        else:
            return f"Your answer is partially correct but lacks depth. Please review: {', '.join(missed_keywords[:3])}."
    
    elif grade == 1:
        return "Your answer is not clear or detailed enough. Please revisit the core concepts."
    
    else:  # grade == 0
        return "The answer is incorrect, incomplete, or irrelevant to the question."


# --- 4. MAIN GRADING LOOP ---

results_list = []
WEIGHT_GLOBAL = 0.65  # Weight for semantic similarity
WEIGHT_LOCAL = 0.35   # Weight for keyword matching

unique_questions = df['Question'].unique()
total_questions = len(unique_questions)

print(f"\nStarting grading process for {total_questions} unique questions...\n")

for q_idx, question in enumerate(unique_questions, 1):
    print(f"Processing question {q_idx}/{total_questions}: {question[:60]}...")
    
    df_question = df[df['Question'] == question].copy()
    
    ref_answer_raw = df_question['Reference Answer'].iloc[0]
    ref_answer_clean = clean_text(ref_answer_raw)
    
    # Dynamic keyword count based on answer length
    ref_word_count = len(ref_answer_raw.split())
    
    if ref_word_count < 15:  # Very short answer (definition-style)
        top_n_keywords = 2
    else:
        # One keyword per ~12 words, min 3, max 8
        top_n_keywords = min(8, max(3, ref_word_count // 12))
    
    # --- FIX: Replaced unicode arrow with standard dash-arrow ---
    print(f"  Reference length: {ref_word_count} words -> Extracting {top_n_keywords} keywords")
    
    # Extract keywords from reference answer
    try:
        keywords_data = kw_model.extract_keywords(
            ref_answer_raw, 
            keyphrase_ngram_range=(1, 3),  # Extract 1-3 word phrases
            stop_words='english', 
            use_mmr=True, 
            diversity=0.7, 
            top_n=top_n_keywords 
        )
        extracted_keywords = [kw[0] for kw in keywords_data]
    except Exception as e:
        print(f"  Warning: Keyword extraction failed - {e}")
        extracted_keywords = []

    df_question['Extracted_Keywords'] = ", ".join(extracted_keywords)

    # Pre-encode keywords for embedding-based matching
    kw_embeddings = None
    if extracted_keywords:
        try:
            kw_embeddings = sbert_model.encode(extracted_keywords, convert_to_tensor=True)
        except Exception as e:
            print(f"  Warning: Keyword embedding failed - {e}")
            kw_embeddings = None

    # Encode reference answer
    ref_embedding = sbert_model.encode(ref_answer_clean, convert_to_tensor=True)
    
    # Clean and encode all student answers for this question
    df_question['Cleaned_Student_Answer'] = df_question['Student Answer'].apply(clean_text)
    student_answers_list = df_question['Cleaned_Student_Answer'].tolist()
    student_embeddings = sbert_model.encode(student_answers_list, convert_to_tensor=True)
    
    # Calculate global semantic similarity scores
    global_scores = util.pytorch_cos_sim(student_embeddings, ref_embedding).cpu().numpy().flatten()
    
    # Process each student answer
    all_final_scores = []
    all_grades = []
    all_feedback = []

    for i, student_ans in enumerate(student_answers_list):
        # Check for empty answers
        if is_empty_answer(student_ans):
            all_final_scores.append(0.0)
            all_grades.append(0)
            all_feedback.append("No answer provided.")
            continue
        
        g_score = global_scores[i]
        hits = 0
        missed_keywords = []
        
        # Embedding-based keyword matching (replaces fuzzy matching)
        if extracted_keywords and kw_embeddings is not None:
            try:
                # Encode student answer
                student_embedding = sbert_model.encode(student_ans, convert_to_tensor=True)
                
                # Calculate similarity between each keyword and student answer
                similarities = util.pytorch_cos_sim(kw_embeddings, student_embedding).cpu().numpy().flatten()
                
                # Keywords with similarity >= 0.65 are considered "found"
                KEYWORD_THRESHOLD = 0.65
                
                for idx, kw in enumerate(extracted_keywords):
                    if similarities[idx] >= KEYWORD_THRESHOLD:
                        hits += 1
                    else:
                        missed_keywords.append(kw)
                
                l_score = hits / len(extracted_keywords)
                
            except Exception as e:
                # Fallback to old fuzzy matching if embedding fails
                print(f"  Warning: Embedding matching failed, using fuzzy fallback - {e}")
                for kw in extracted_keywords:
                    if fuzz.partial_token_set_ratio(kw, student_ans) >= 80:
                        hits += 1
                    else:
                        missed_keywords.append(kw)
                l_score = hits / len(extracted_keywords)
        else:
            l_score = 0.0
        
        # Calculate hybrid score
        hybrid_avg = (g_score * WEIGHT_GLOBAL) + (l_score * WEIGHT_LOCAL)
        final_score = max(g_score, hybrid_avg)
        
        # Apply length-based normalization
        score_before_length = final_score
        final_score = normalize_by_length(final_score, student_ans, ref_answer_clean)
        is_short = (final_score < score_before_length)
        
        # Apply negation detection penalty (only if score > 0.5)
        has_negation_issue = False
        if final_score > 0.5:
            neg_penalty = check_negation_mismatch(student_ans, ref_answer_clean)
            if neg_penalty < 1.0:
                final_score *= neg_penalty
                has_negation_issue = True
        
        # Assign grade and generate feedback
        grade = assign_grade(final_score)
        feedback = generate_natural_feedback(grade, missed_keywords, is_short, has_negation_issue)

        all_final_scores.append(final_score)
        all_grades.append(grade)
        all_feedback.append(feedback)

    # Store results
    df_question['Global_Context_Score'] = global_scores
    df_question['Hybrid_Score'] = all_final_scores
    df_question['Assigned_Grade'] = all_grades
    df_question['Feedback'] = all_feedback
    results_list.append(df_question)

print("\nGrading complete. Preparing output...\n")

# --- 5. SAVE OUTPUT ---
if results_list:
    final_results_df = pd.concat(results_list, ignore_index=True)
    
    # Generate output filename
    base_name = os.path.splitext(os.path.basename(std_path))[0]
    output_dir = os.path.dirname(std_path) or '.'
    output_csv_file = os.path.join(output_dir, f"{base_name}_GRADED.csv")
    
    # Save to CSV
    final_results_df.to_csv(output_csv_file, index=False)
    
    # Print summary statistics
    print("=" * 60)
    print("GRADING SUMMARY")
    print("=" * 60)
    print(f"Total students processed: {final_results_df['Student ID'].nunique()}")
    print(f"Total answers graded: {len(final_results_df)}")
    print(f"\nGrade Distribution:")
    grade_counts = final_results_df['Assigned_Grade'].value_counts().sort_index(ascending=False)
    for grade, count in grade_counts.items():
        percentage = (count / len(final_results_df)) * 100
        print(f"  Grade {grade}: {count:3d} ({percentage:5.1f}%)")
    print(f"\nAverage Score: {final_results_df['Hybrid_Score'].mean():.3f}")
    print(f"Average Grade: {final_results_df['Assigned_Grade'].mean():.2f}")
    print("=" * 60)
    print(f"\nSUCCESS: Results saved to:\n   {output_csv_file}")
    print("=" * 60)
else:
    print("ERROR: No results generated.")
    sys.exit(1)